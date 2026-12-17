# CRM Product & Marketing Analysis — WEA Pharma ERP

**Document type:** Product, positioning, and go-to-market analysis (analysis only — no application code, schema, config, or data was changed)
**Analysis date:** 2026-12-15
**Subject:** The Django application in this repository (project package `config`, 13 business apps)
**Method:** Documentation review (all 18 files in `docs/` plus `AGENTS.md`), then verification against code (models, URLs, services, templates, settings, management commands, tests). Where docs and code disagree, code wins and the discrepancy is listed in §2.4.

> **How to read the evidence labels**
> **Implemented** = verified in code · **Partially Implemented** = exists but incomplete · **Documented Only** = in docs, not verified in code · **Planned** = stated as future · **Unverified** = insufficient evidence.
> Statements are tagged **[Fact]** (verified), **[Hypothesis]** (strategic assumption), or **[Recommendation]**.

---

## 0. Executive Summary

**What the product actually is.** [Fact] It is **not a generic CRM**. It is an Arabic-first (RTL), Egyptian-market **pharma/supplement distribution and field-force ERP/CRM hybrid**, built for one company (WEA Pharma). Its CRM core (customers, doctors/pharmacies, geo-verified field visits, visit plans, agreements) is bolted directly to **sales orders, purchasing, multi-warehouse inventory with batch/expiry, treasury vaults, customer/vendor ledgers, a double-entry general ledger, HR/attendance/payroll, and scoped performance reporting**. The sales rep's visit, the order they take, the collection they receive, and the cash in their vault live in one system under one permission model.

**Why that matters commercially.** Most competitors do one of two things: CRM/field-force (Veeva, Synapse, MedicalRep, Fox) *or* ERP (Odoo, local accounting systems). This codebase does both, with a territory-based (governorate → brick) data-isolation model that is more granular than typical CRM role models. The most defensible pitch is **"one system from the rep's GPS-verified visit to the accountant's ledger"** for mid-size Egyptian pharma/supplement/FMCG-health distributors.

**The five findings that matter most**

1. **Real moat: territory-scoped, audited, field-to-finance integration** (visit → order → stock → collection → vault → ledger → GL), all permissioned by configurable scopes (`OWN/BRICK/AREA/ALL`). Verified, not just documented.
2. **It is single-tenant and WEA-branded.** No tenant/organization model exists; `CompanyProfile` is a singleton with WEA defaults (name, tax ID, phone, email) and settings default to a PythonAnywhere host. **It cannot be sold as multi-customer SaaS today.** The realistic model is *one deployment per customer* (managed hosting or licence).
3. **Strong engineering foundation, not yet "sellable-clean".** 123k lines of Python, ~930 test methods, atomic services, audit trail — but the repo's own tracker lists **43 of 83 audit findings not started**, 4 blocked on credential rotation/Git-history cleanup, and a baseline test run with 21 failures + 4 errors (re-run result in §12.2).
4. **Real gaps buyers will ask about:** no Egyptian e-invoicing (ETA) integration, no offline mode/PWA, no email/WhatsApp/SMS integration, no public REST/token API, no 2FA, no sample-stock deduction, Arabic-only UI (English UI unverified), and no CI/Docker or root README.
5. **Best first market:** Egyptian pharma/nutraceutical/medical-supply **manufacturers-and-distributors with 15–100 staff and field reps** who run on Excel plus a separate accounting package — the exact profile of WEA itself (the system was shaped around WEA's own Excel workbook `__حسابات WEA 2027_.xlsx`).

**Sell this:** a *managed, per-customer-deployed* "Pharma Field-Force + Distribution ERP" for Egypt, with onboarding/migration included. **Don't sell:** self-serve SaaS, or a "general CRM" to every industry.

---

## 1. Sources Reviewed & Limitations

### 1.1 Documentation (authority ranking)

| Rank | File | Use | Reliability note |
|---|---|---|---|
| 1 | `AGENTS.md` (project root) | Business rules, current state | Most current; dense; items 1–23 |
| 2 | `docs/BLOCKERS_AND_DECISIONS.md` (2026-12-12) | Locked decisions, open blockers | Current |
| 3 | `docs/REMEDIATION_TRACKER.md` (2026-12-05/11/12) | Audit findings & fixes | Test baseline is dated (see §12.2) |
| 4 | `docs/ARCHITECTURE.md`, `AUTHORIZATION.md`, `BUSINESS_LOGIC.md`, `API_REFERENCE.md` | Design, rules, endpoints | Contain stale statements (§2.4) |
| 5 | `docs/DEPLOYMENT.md`, `DEPLOYMENT_CHECKLIST.md`, `PRODUCTION_DEPLOYMENT_AND_LOCAL_DB_SYNC.md`, `DATABASE_HANDLING.md`, `CREDENTIAL_ROTATION_AND_GIT_CLEANUP.md` | Operations | Hosting hard-wired to PythonAnywhere + MySQL + Cloudflare R2 |
| 6 | `docs/notifications-deep-linking.md` | Push/Capacitor contract | Requires external Firebase + native app |
| 7 | `docs/UI_UX_GUIDE.md`, `CODING_STANDARDS.md`, `TESTING.md`, `WORKBOOK_2027_MAPPING.md`, `WEA_DATA_RESET_AND_REIMPORT_GUIDE.md`, `docs/README.md` | Supporting | — |

There is **no root `README.md`**, no user manual, and no end-user guide. [Fact]

### 1.2 Code inspected
All 13 apps: `accounts`, `master_data`, `contacts`, `catalog`, `inventory`, `purchases`, `treasury`, `sales`, `activities`, `reports`, `notifications`, `accounting`, `hr` — models (≈129 model classes), URL maps, services, settings, 21 management commands in `master_data` + others, 150 templates, and 60+ test modules.

### 1.3 Limitations (impact on conclusions)
- **No live UI session.** I did not run the app in a browser, so UX quality, visual polish, and mobile behaviour are judged from templates/docs only → *screenshots and demo plans in §8–9 must be validated visually before recording.*
- **No production data inspected** (`db.sqlite3` and `wea_local` MySQL were deliberately not queried). Real-world data volume/performance is **Unverified**.
- **Competitor data** comes from a web-search summary (vendor pages via aggregated results); prices change and some sources are marketing pages. Treat §7 as **a starting point to re-verify before publishing any comparison**.
- **Native mobile app (Capacitor)** is not in this repo; only its server contract is. Mobile-app behaviour is **Unverified**.
- Legal/regulatory statements in the code/docs (e.g., "Egyptian Labor Law No. 14 of 2025 preset") are **Documented Only** as to legal accuracy; I did not validate them.

---

## 2. Application Understanding

### 2.1 Architecture snapshot [Fact]

| Item | Finding | Evidence |
|---|---|---|
| Stack | Django 4.2.13, server-rendered templates, Tailwind via CDN, Leaflet maps, AJAX; no DRF, no Celery | `requirements.txt`, `AGENTS.md §B` |
| DB | MySQL (prod/local), SQLite for isolated tests | `config/settings.py` L134–150 |
| Files | Cloudflare R2 (strict in production) | `config/settings.py` L232–285, `master_data/storage.py` |
| Hosting target | PythonAnywhere (documented) or Linux VPS/gunicorn | `docs/DEPLOYMENT.md` |
| Language/currency/TZ | Arabic RTL, EGP, `Africa/Cairo` | settings, templates |
| PDFs | ReportLab + Arabic reshaper/bidi | `master_data/pdf_*.py`, `requirements.txt` |
| Push | Firebase FCM HTTP v1 | `notifications/fcm_provider.py` |
| Geocoding | Google / Nominatim / Photon with 24h cache + rate limit | `master_data/views.py` L1262–1480, `PERF-05` |
| Size | ~123k Python LOC (excl. migrations), 150 templates, 927 `test_` methods | file scan |
| Tenancy | **Single-company only.** No tenant/organization field anywhere; `CompanyProfile` singleton | `master_data/models.py` `CompanyProfile` |

### 2.2 Module map

| App | One-line purpose | Key models | Status |
|---|---|---|---|
| `accounts` | Users, 5 canonical roles, permission registry, scope engine, security audit | `Role`, `RoleModuleScope`, `SecurityAuditLog`, `UserSettings` | Implemented |
| `master_data` | Areas (governorate→brick), company/branding, settings, dashboard, Excel engine, PDFs, backups, R2 | `Area`, `CompanyProfile`, `AccountTypeReportGroup`, `ERPAttachment` | Implemented |
| `contacts` | Doctors/pharmacies/customers/vendors, addresses+GPS, timeline, todos | `Contact`, `ContactAddress`, `ContactActivity`, `ContactTodo` | Implemented |
| `catalog` | Products, categories, tiered volume discounts, price lists | `Product`, `ProductVolumeDiscountTier`, `ProductPriceList` | Implemented |
| `inventory` | Warehouses, stock, lots (batch/expiry), memos, transfers | `Warehouse`, `InventoryStock`, `InventoryLot`, `ProductTransferRequest` | Implemented |
| `purchases` | POs, receiving, returns, supplier invoices | `PurchaseOrder`, `PurchaseReturnOrder` | Implemented |
| `treasury` | Vaults, deposits/withdrawals/transfers, vendor payments, vendor ledger | `Vault`, `VaultTransaction`, `VendorPayment`, `VendorAccount` | Implemented |
| `sales` | Orders, returns, collections, customer ledger | `SalesOrder`, `Collection`, `CustomerAccount`, `CustomerTransaction` | Implemented |
| `activities` | Visits, plans, agreements, templates/questionnaires, agenda, approvals, GPS | `Visit`, `VisitPlan`, `VisitTemplate(Question)`, `Agreement`, `VisitExpense` | Implemented |
| `reports` | Performance workspace + DB-driven Reports Engine | `ReportDefinition`, `visit_analytics.py` | Implemented; 3 dormant models (§2.4) |
| `notifications` | Role-rule-driven in-app + push notifications | `Notification`, `RoleNotificationRule`, `NotificationDevice` | Implemented; some events not emitted |
| `accounting` | Double-entry GL, COA, fiscal periods, vouchers, bills, statements | `Account`, `JournalEntry`, `FiscalPeriod`, `ExpenseVoucher`, `VendorBill` | Implemented; **not production-activated** (open blockers) |
| `hr` | Employees, leave, attendance, payroll, advances, targets/incentives, EOS | 38 models incl. `Employee`, `PayrollRun`, `AttendanceRecord` | Implemented; **not production-activated** |

### 2.3 Core end-to-end workflows [Fact]

**A. Field-to-cash (the signature workflow)**
1. Manager builds a **bulk visit plan** for reps by area/brick/customer filters (`/planned-visits/`, `activities/plan_service.py`); reps without `activities:visits/approve` submit it as `pending`.
2. Rep opens **Agenda** (`/agenda/`), starts a visit; server verifies **GPS distance** to the chosen customer address (`master_data/gps_utils.py`, `LocationSettings.verify_visit_location`); bypass requires one of three stage-specific permissions.
3. Rep answers a configurable **visit questionnaire** (template questions incl. suggested/detailed products; outcome question `visit_outcome`).
4. Rep creates a **sales order** for a customer with live available stock (`/sales/`, `SalesOrderService`), credit/discount/tax lines; order may be auto-approved if the rep holds `sales:orders/approve`.
5. Order is prepared/delivered → stock out from the **rep or main warehouse** with lot/batch tracking; `CustomerTransaction` raises receivable.
6. Rep records a **collection** into their **vault** (auto-provisioned per rep); capped at order remaining balance; immutable + reversible.
7. Accountant/manager sees it in **vault ledgers, customer statement (PDF), performance dashboard, and the GL** (`ERPAccountingBridge`).
8. Every mutation writes `SecurityAuditLog`; managers receive scoped notifications.

**B. Procure-to-pay:** PO → approve → receive (weighted-average cost recalculated, lots created) → vendor invoice → vendor payment (vault-balance guard with explicit override permission) → vendor ledger → GL.

**C. Hire-to-pay:** Employee → branch/schedule → GPS attendance → leave (separate casual/annual pools) → monthly payroll run (gross accrual, advance/custody offsets, rewards/penalties/incentives from sales targets) → disbursement from vault → GL.

**D. Management reporting:** scoped `/home/` dashboard → `/performance/overview/` → composable `/reports/<slug>/` with HTML/PDF/Excel parity.

### 2.4 Documentation ↔ implementation discrepancies

| # | Topic | Docs say | Code/other docs show | Treatment |
|---|---|---|---|---|
| 1 | Anti-self-approval | `ARCHITECTURE.md` (SalesOrder, Agreement bullets) still says "Anti-self-approval enforced" | `AGENTS.md §C.11` and `BLOCKERS_AND_DECISIONS` Q4.4: removed; authorized approvers may self-approve | Treat as **removed** (newer). Marketing must not claim "no self-approval". |
| 2 | Per-user scope overrides | `ARCHITECTURE.md` ER shows `UserModuleScope`; Role bullet mentions it | `AGENTS.md §C.1`: per-user overrides removed; `accounts/models.py` has only `RoleModuleScope` | Role-only. |
| 3 | GPS bypass permission | `ARCHITECTURE.md` cites single `activities:visits/bypass_gps` | `AGENTS.md §C.15`: replaced by 3 stage-specific permissions | Use the 3-permission model. |
| 4 | Notification events | "87 events across 12 apps" | `notifications/registry.py` has ~100 dotted keys (not a clean count); `REMEDIATION_TRACKER AUD-015`: **18 HR/Accounting events registered but not emitted** | Say "dozens of events"; don't quote 87 externally. |
| 5 | Permission count | `AGENTS.md`: "259 synced permissions" | `sync_permissions` verified output in tracker: "246 registered" | Don't publish a number. |
| 6 | Reports models | `CustomerCall`, `CoachingEvaluation`, `SalesTarget` exist in `reports/models.py` | No views/templates/URLs use them (only admin, notification registry, services) | **Partially Implemented / dormant** — do not market call logging, coaching, or sales targets *in reports*. (Role-based targets in `hr` are separate and real.) |
| 7 | Visit samples | `VisitSampleItem` stores samples per visit | Only used in admin inline and visit export; no UI form flow found, no stock deduction found | **Partially Implemented** — don't claim sample inventory control. |
| 8 | Test health | `TESTING.md`/tracker: baseline 21 failed + 4 errors (2026-12-05) | Re-run result in §12.2 | Use re-run result. |

---

## 3. Product Understanding & Positioning

### 3.1 Descriptions

**One sentence.** An Arabic-first system that connects pharma sales reps' GPS-verified field visits to orders, stock, collections, cash vaults, accounting, and payroll — with every manager seeing only their own territory.

**Short (social/ads).** Visits, orders, stock, collections, and accounts in one Arabic system — built for pharma and supplement distributors. Every rep, manager, and accountant sees exactly their territory, and every action is audited.

**Professional (website/proposal).** The platform manages the full commercial cycle of a pharmaceutical or health-products distributor: customers and doctors, planned and unplanned field visits with GPS verification and configurable questionnaires, sales orders and returns against live multi-warehouse stock with batch and expiry tracking, collections into representative cash vaults, supplier purchasing and payments, customer and vendor ledgers, a double-entry general ledger, and HR with attendance and payroll. Access is controlled by roles and territory scopes (own, brick, area, all), reports export to Excel and PDF in Arabic, and push notifications keep managers informed.

**Comprehensive.** See §4 — the platform spans 13 modules. Its intended users are company owners, sales/area managers, medical and sales reps, warehouse staff, accountants, and HR. Its business value is *control and visibility*: one record of every visit, order, stock movement, and payment, tied together so management can see who visited whom, what was sold, what was collected, and what is still owed — without reconciling spreadsheets. (No quantified improvement is claimed; none has been measured.)

**Elevator pitch (30s).** "Your reps visit doctors and pharmacies, take orders, and collect cash — and today that lives in WhatsApp, Excel, and paper. We give you one Arabic system where each rep's visit is GPS-verified, the order is checked against live stock by batch, the collection goes into that rep's vault, and your accountant and area managers see it immediately, each only in their own territory. It's built from a real Egyptian pharma distributor's workflow, not adapted from a Western CRM."

### 3.2 Product category

| Option | Verdict | Reason |
|---|---|---|
| Traditional CRM | ❌ | CRM is ~25% of the system; no marketing automation, no email/pipeline-deal model |
| Sales management system | ◑ | Accurate but undersells finance/HR |
| ERP/CRM hybrid | ✅ (internal truth) | Orders, stock, treasury, GL, HR are first-class |
| **Industry-specific platform** | ✅ **Recommended** | Pharma-specific: batch/expiry, doctors/pharmacies, specialty/account-type groups, brick territories, Egyptian payroll/leave rules |

**Recommended positioning:** **"Pharma Field-Force & Distribution Management Platform" (Arabic-first, Egypt).** Avoid the word "CRM" as the headline (it triggers comparison with HubSpot/Zoho, where this product loses on integrations and self-service). Use "CRM" in SEO, not in positioning. [Recommendation]

### 3.3 Unique selling points (ranked)

| # | Capability | How it works | Why it matters | Who cares | Marketing line | Differentiating? | Status |
|---|---|---|---|---|---|---|---|
| 1 | **Field-to-ledger integration** | Visit, order, stock, collection, vault, ledger, GL all share records & permissions (`sales/services.py`, `treasury/services.py`, `accounting/posting_service.py`) | Removes re-keying and "which number is right?" disputes between sales and accounting | Owners, finance, sales directors | "From the rep's visit to the accountant's ledger, one record." | **Genuine** vs pure field CRMs; Odoo can do similar via modules | Implemented |
| 2 | **Territory-scoped access (OWN/BRICK/AREA/ALL)** incl. fail-closed managers, IDOR-guarded detail pages | `accounts/scope_service.py` `ScopeResolutionService`; role-level `RoleModuleScope`, separate view/manage scopes | A Cairo manager can't see Giza; a rep can't see peers | Multi-region distributors | "Every manager sees their territory — and only their territory." | **Genuine** (more granular than typical CRM roles); tested | Implemented |
| 3 | **GPS-verified visits with auditable exceptions** | Server-side distance check per customer address; 3 stage-specific bypass permissions; forced-bypass flags recorded; one open visit per rep (DB constraint) | Proof of visit; reduces fabricated reports | Sales managers, owners | "Know that the visit really happened — and who overrode it." | Common in pharma CRMs (not unique); the **audited bypass model** is a nice detail | Implemented |
| 4 | **Visit questionnaires + counted-visit analytics** | Configurable templates/questions; outcome question drives "counted vs unsuccessful" in one analytics service (`reports/visit_analytics.py`) | KPIs you can trust and explain | Sales managers | "KPIs from one definition of a successful visit." | Moderate | Implemented |
| 5 | **Rep custody: auto warehouse + vault, collection caps, reversals** | `ensure_representative_resources`; immutable `Collection`/`VendorPayment` with atomic reversal; vault overdraft only via explicit permission | Cash accountability at rep level — a real pain in Egyptian distribution | Owners, accountants | "Every rep has their own stock and their own cash — reconciled." | **Genuine**, rare in CRMs | Implemented |
| 6 | **Batch/expiry inventory, memos, transfers (net-delta edits)** | `InventoryLot`, `InventoryMemo`, `ProductTransferRequest` | Pharma compliance & recall readiness | Warehouse, QA, owners | "Know which batch is where." | Standard in pharma ERPs; FEFO picking **not verified** | Implemented (FEFO: Unverified) |
| 7 | **Arabic RTL end-to-end incl. PDFs & Arabic-normalized search** | `master_data/search_utils.py`, `pdf_core.py` | Local-market fit | All Arabic-speaking buyers | "Arabic from login to invoice PDF." | Genuine vs foreign CRMs; **not** vs local competitors | Implemented |
| 8 | **Configurable account-type report groups with reconciling totals** | `AccountTypeReportGroup`; auto "unclassified" group so totals reconcile to 100% | Reports leadership trusts | Sales directors | "Reports that always add up." | Niche but demonstrable | Implemented |
| 9 | **HR + attendance (GPS branches) + payroll tied to sales targets & GL** | `hr/*`, payroll → vault → GL | One system for staff, field, cash | Owners, HR | "Payroll that knows about advances, custody, and sales incentives." | Differentiating **as a bundle**; payroll is built to WEA's workbook | Implemented; not production-activated |
| 10 | **Full audit trail + approval hub + notifications by role rule** | `SecurityAuditLog`, `ApprovalAuditLog`, `RoleNotificationRule` | Accountability | Owners, auditors | "Who did what, when." | Standard-to-good | Implemented (some HR/accounting events not emitted) |
| 11 | **Excel import/export engine** | 10 importers with dry-run/error file (`master_data/excel_importers.py`) | Eases migration from Excel | Every prospect | "Bring your Excel; we load it." | Standard, but important for sales | Implemented |

**Basic/expected (don't lead with):** contact records, products, order lists, PDF printing, user management, dashboards.

### 3.4 Honest limitation to message carefully
The **"one deployment per customer" reality** (no multi-tenancy) means the pitch must be *"your own private system"* — which is, in fact, a selling point for data-conscious pharma buyers.

---

## 4. Detailed Feature Analysis by Module

Legend for **Marketing**: 🔴 major selling point · 🟠 supporting · ⚪ expected · ⚫ internal. **Demo**: ✔ yes / ◐ brief / ✘ no.

### 4.1 `activities` — Field Visits, Plans, Agreements, Agenda, Approvals
- **Purpose:** Run and control the field team.
- **Features:** Bulk planning by area/brick/customer filters with plan ID, revision, copy, controlled edit sessions and edit requests; unplanned visits atomically created+started; one-open-visit DB constraint; GPS check on start and end, per customer address with immutable address/GPS snapshots; visit templates with question types (single/multiple choice, text, textarea, number, date, rating, suggested/detailed products); approval workflow; agreements (doctor commitments) with timeline; visit expenses; agenda with todos; approvals hub; any-stage deletion with snapshot audit.
- **How it works:** manager plans → rep sees agenda → start (GPS) → questionnaire → finish → manager approves (if needed) → analytics.
- **Users:** reps, area managers, sales director.
- **Problems solved:** unverifiable visits, no plan-vs-actual, ad hoc reporting, approval by WhatsApp.
- **Benefits:** proof of activity; plan adherence; consistent visit data. (No numbers claimed.)
- **Marketing:** 🔴 **Demo:** ✔ **Status:** Implemented. **Gaps:** `VisitSampleItem` has no UI flow (Partially).
- **Evidence:** `activities/views.py`, `plan_service.py`, `visit_outcome.py`; models `Visit`, `VisitPlan`, `VisitTemplateQuestion`, `Agreement`; URLs `/planned-visits/`, `/visits/create/`, `/agenda/`, `/approvals/`; tests `activities/tests_gps_*.py`, `tests_plan_editing_and_copy.py`.

### 4.2 `contacts` — Customers, Doctors, Pharmacies, Vendors
- **Features:** Contacts with status (`customer`/`lead`/`inactive`), specialty & account-type taxonomy, multiple addresses each with own GPS, communication methods (incl. WhatsApp as a *contact detail*, not an integration), todos, timeline, comments, attachments, Gold flag, credit limit, Excel import/export, Arabic-normalized search, duplicate-visit check.
- **How:** list with scoped filters → detail with 360° tabs (visits, orders, balance, timeline).
- **Users:** reps, managers, accountants. **Problems:** duplicate customer lists, no address-level GPS, mixed customer/lead data.
- **Marketing:** 🟠 (customer 360 is expected; *per-address GPS tied to visit verification* is the valuable part). **Demo:** ◐. **Status:** Implemented.
- **Evidence:** `contacts/models.py` (`Contact`, `ContactAddress`), `/contacts/<pk>/overview/`, `contacts/tests_address_workflow.py`. UDF settings: `master_data.ContactFieldSetting` (UI depth Unverified).

### 4.3 `sales` — Orders, Returns, Collections, Customer Ledger
- **Features:** Order lifecycle with live-stock validation, per-line discount/tax, volume discount tiers, net-delta editing in all non-cancelled states; sales returns bounded by returnable quantity with resalable vs damaged split; collections capped to order remaining balance, reversible; customer account/transactions with overdue/due-this-month balances; non-cash settlements; PDFs (order, return, customer statement); Excel export/import (collections).
- **Users:** reps, sales ops, accountants. **Problems:** overselling, disputed balances, edits breaking accounts.
- **Marketing:** 🔴 (as part of field-to-cash). **Demo:** ✔. **Status:** Implemented.
- **Evidence:** `sales/services.py`, `sales/models.py`, `master_data/pdf_views.py`; tests `sales/tests_financial_refactor.py`, `tests_customer_ledger_fixes.py`.

### 4.4 `purchases` & `treasury` — Procurement and Cash
- **Features:** PO pipeline, receiving with weighted-average cost, returns, invoice posting/undo; vaults (rep, main, bank-like), deposits/withdrawals/transfers, vendor payments with permission-gated overdraft, vault zero-balance settlement (`treasury:vaults/settle`), vendor ledger/installments, settlements with zero cash impact, `عجز` deficit display.
- **Marketing:** 🟠 (cash control is strong for owners). **Demo:** ◐ (vault + collection link). **Status:** Implemented.
- **Evidence:** `purchases/services.py`, `treasury/services.py`, `treasury/tests_vault_settlement.py`, `SEC-01/02` fixes.

### 4.5 `inventory` + `catalog`
- **Features:** Products (SKU, barcode, categories), price lists, volume discount tiers; warehouses (main/rep), stock by lot (batch & expiry configurable as optional/mandatory), memos (in/out), inter-warehouse transfers executing atomically within same governorate.
- **Marketing:** 🟠 (batch/expiry matters in pharma). **Demo:** ◐. **Status:** Implemented. FEFO picking, recall-by-batch report: **Unverified**.
- **Evidence:** `inventory/models.py` (`InventoryLot.expiry_date`), `inventory/services.py`, `CompanyProfile.use_batch_number/use_expiry_date`.

### 4.6 `accounting` — General Ledger & Financials
- **Features:** Chart of accounts, fiscal years/periods (closed-period lock), immutable balanced journals, operating expense vouchers (brick + responsible user), vendor bills, reconciliation, monthly P&L, balance sheet/cash flow, unified 7-source financial dashboard (cash vs accrual vs contractual vs subledger), coded-column exports, opening-balance cutover command.
- **Users:** accountants, owner. **Problems:** accounting separate from operations.
- **Marketing:** 🟠 (powerful but needs accountant trust). **Demo:** ◐. **Status:** Implemented in code; **production activation blocked** by supplier reconciliation, equity classification, and cutover approval (`BLOCKERS_AND_DECISIONS` Blockers 3–5). **Not** an Egyptian tax/e-invoice solution.
- **Evidence:** `accounting/posting_service.py`, `accounting_init_opening_balances`, `accounting/tests_*.py`.

### 4.7 `hr` — HR, Attendance, Payroll
- **Features:** Employees (optional link to a system user), branches with map picker, role salary defaults, documents, leave (configurable entitlement rules, casual/annual pools, ledger), GPS attendance (branch policies, exception requests, corrections), meetings attendance, payroll runs with payslips, advances (vault vs payroll-only), penalties/rewards, role-based sales targets & incentives, EOS settlement, company policy lists.
- **Marketing:** 🟠 as a bundle; ⚫ if sold to buyers who already have HR software. **Demo:** ◐. **Status:** Implemented; policy parameters configurable; **not yet activated in production** and built to WEA's payroll workbook (`WORKBOOK_2027_MAPPING.md`) — other companies need configuration review.
- **Evidence:** `hr/models.py` (38 models), `hr/payroll_service`-style services, `hr/tests_*.py`.

### 4.8 `reports` & dashboard
- **Features:** Scoped `/home/` dashboard (role-gated charts, Governorate→Brick and Rep→Area sunbursts); `/performance/overview/` with multi-sheet Excel/PDF export; `/reports/<slug>/` engine with 4 seeded definitions (user performance, customer field activity, customer financial, account status) and admin-defined report definitions; per-rep statistics.
- **Marketing:** 🔴 (visual, demonstrable). **Demo:** ✔. **Status:** Implemented. **Dormant:** `CustomerCall`, `CoachingEvaluation`, `SalesTarget` (no UI).
- **Evidence:** `reports/visit_analytics.py`, `section_registry.py`, `engine.py`, migration `0004_seed_builtin_reports.py`.

### 4.9 `accounts` — Security & RBAC
- **Features:** 5 canonical roles, role-level permission matrix & scopes, role duplication, login throttling (cache-based, 5 min), audit log UI (superadmin), user lifecycle with lockout safeguards.
- **Marketing:** 🟠 (security slide). **Demo:** ◐. **Status:** Implemented. **Gaps:** min password length 6, no 2FA, no SSO.
- **Evidence:** `accounts/scope_service.py`, `accounts/views.py` L80–144, `config/settings.py` L213.

### 4.10 `notifications`
- **Features:** In-app inbox, role-rule configuration, FCM push queue, device registry, deep links. Server side verified; push needs Firebase credentials and a native Capacitor wrapper (not in repo).
- **Marketing:** ⚪/🟠. **Demo:** ✘/◐. **Status:** Implemented server-side; mobile **Unverified**; 18 HR/Accounting events not emitted.

### 4.11 `master_data` — Settings, Excel, PDF, Ops
- **Features:** Area hierarchy (Egypt governorates via `setup_egypt_areas`), branding (company profile/logo), per-module settings, classification taxonomy, report groups, attachments (R2), Excel import engine (preview → errors file → commit), DB backup/restore/verify commands, `/healthz/`.
- **Marketing:** ⚪; **but Excel import & backup tooling are strong sales-risk reducers.** **Demo:** ◐ (import). **Status:** Implemented.

### 4.12 Prioritized top features (14 — not inflated)

| Rank | Feature | Why |
|---|---|---|
| 1 | Field-to-ledger integrated workflow | Core differentiator |
| 2 | Territory-scoped permissions (OWN/BRICK/AREA/ALL) | Trust & isolation |
| 3 | GPS-verified visits with audited bypass | Visual & provable |
| 4 | Rep-level warehouse + vault custody | Cash accountability |
| 5 | Sales orders against live batch-level stock | Operational core |
| 6 | Collections with caps + audited reversals | Finance trust |
| 7 | Visit plans (bulk create, approve, edit, copy) | Management control |
| 8 | Performance dashboard & per-rep analytics | Executive demo |
| 9 | Reports Engine with PDF/Excel parity | Managers' deliverable |
| 10 | Customer/vendor ledgers & Arabic PDF statements | Daily accountant value |
| 11 | Excel import with preview/error file | Eases migration |
| 12 | General ledger auto-posting bridge | Finance upsell |
| 13 | HR attendance + payroll + incentives | Bundle value |
| 14 | Audit trail + approval hub + notifications | Governance |

---

## 5. Target Market & Ideal Customers

> All industry rankings below are **[Hypothesis]** based on product fit; no market research or customer interviews exist in the repo.

### 5.1 Industry analysis

| Industry | Fit drivers | Key modules | Buyer | Objections | Attractiveness | Ease of access |
|---|---|---|---|---|---|---|
| **1. Pharma/supplement manufacturers & distributors (Egypt)** | Doctor/pharmacy visits, batch/expiry, rep cash, territories | All | Owner / GM / Sales Director | "We have Veeva/Odoo/local CRM", ETA e-invoicing, data privacy | **High** | Medium — small circle, referrals matter |
| **2. Medical-supply & device distributors** | Same field + stock + credit; fewer batch rules | Visits, sales, inventory, ledger | Owner / Sales manager | Need serials/warranty (not built) | High | Medium |
| **3. Cosmetics & personal-care distributors w/ pharmacy channel** | Pharmacy visits, route selling, collections | Visits, sales, collections | Sales director | Brand marketing tools absent | Med-High | Medium |
| **4. FMCG / food distributors with van or rep sales** | Route sales, collections, stock | Sales, vaults, plans | Owner / Ops manager | Needs offline/handheld, van-sales features (unverified) | Medium | Medium-Easy (many) |
| **5. Veterinary/agri-input distributors** | Doctor/vet & dealer visits, credit | Visits, sales | Owner | Domain taxonomy changes (configurable) | Medium | Medium |
| **6. Building-materials / spare-parts wholesalers** | Credit, collections, branches | Sales, treasury, ledger | Owner | Visits less relevant; competes with ERPs | Low-Med | Easy |
| **7. Clinic/lab chains** | Branch HR/attendance | HR only | Admin | Not a fit (no patient/EMR) | **Low** | — |

**Ranking (1 = best)**

| Industry | Fit | Problem severity | Value | Demo ease | Sales access | Customization | Recurring |
|---|---|---|---|---|---|---|---|
| Pharma/supplement mfr-distributors | 1 | 1 | 1 | 1 | 3 | 1 (low) | 1 |
| Medical-supply distributors | 2 | 2 | 2 | 2 | 3 | 2 | 2 |
| Cosmetics/personal care w/ pharmacy channel | 3 | 3 | 3 | 3 | 2 | 2 | 3 |
| FMCG distributors | 5 | 3 | 3 | 3 | 1 | 4 (offline/van) | 3 |
| Vet/agri | 4 | 4 | 4 | 4 | 3 | 3 | 4 |

- **Best overall:** pharma/nutraceutical manufacturers-distributors.
- **Easiest first customers:** people in the **owner's own network** (the product owner already operates in this world) — plus pharma-adjacent distributors who feel the same Excel pain.
- **Strongest long-term:** broader Egyptian pharma + medical-supply distribution (recurring through hosting/support), *if* multi-tenancy or a repeatable deployment kit is built.
- **Do not target initially:** clinic/lab chains, retailers (POS), professional-services CRM, B2B SaaS sales teams, enterprise multinationals (Veeva territory), and anything outside Egypt/Arabic until English UI & localization are verified.

### 5.2 Ideal Customer Profiles

| | ICP A — "Growing local pharma/supplement brand" | ICP B — "Regional medical-supply distributor" | ICP C — "Multi-branch health-products distributor with rep fleet" |
|---|---|---|---|
| Company | Local manufacturer or contract-manufactured brand selling to pharmacies/doctors | Distributes devices/consumables to clinics/hospitals/pharmacies | Distributes multiple brands to pharmacies across governorates |
| Size [Hypothesis] | 15–100 employees, 8–40 reps | 10–60 employees, 5–25 reps | 30–150 employees, 20–60 reps, 2–5 warehouses |
| Users | 8–40 reps, 2–5 managers, 1–3 accountants, warehouse, HR | Sales team, 2 accountants, 1–2 storekeepers | Reps, area managers, accountants, warehouse, HR |
| Current tools | Excel, WhatsApp, local accounting program | Excel + accounting program | Mixed legacy distribution software + Excel |
| Problems | Visit proof, collections, territory visibility, cash custody | Credit and receivables, stock accuracy | Territory control, cash by rep, stock across warehouses |
| Valued features | Visits+GPS, vaults, ledgers, performance reports | Orders, credit, statements | Territory scopes, transfers, vault custody |
| Buyer | Owner/GM; sales director influences | Owner | GM/CFO + sales director |
| Motivators | Control over cash and field | Receivables clarity | Replace several tools |
| Blockers | ETA e-invoice gap, no offline, migration effort, trust in a small vendor | Serial/warranty missing | Scale/performance unproven; legacy-system inertia |

### 5.3 Personas

| Persona | Cares about | Show them |
|---|---|---|
| Owner / GM | Cash, control, who did what | Home dashboard, vault & ledger, audit log |
| Sales director / area manager | Plan vs actual, rep ranking, approvals | Planned visits, approvals hub, performance, per-rep stats |
| Medical/sales rep | Fast daily flow on phone | Agenda, start visit, create order, record collection |
| Accountant | Balances, statements, reversals, GL | Customer/vendor ledger, PDF statement, `/finance/` |
| Warehouse/ops manager | Stock accuracy, transfers | Stock by lot, memos, transfers |
| HR/admin | Attendance, leave, payroll | Attendance, payslip, leave balances |
| IT/decision-influencer | Hosting, security, export | Roles matrix, backups, deployment |

---

## 6. Business Problems & Solutions

| # | Business problem | Traditional approach | Application solution | Operational benefit | Business value | Sales argument |
|---|---|---|---|---|---|---|
| 1 | "Did the rep actually visit?" | WhatsApp photos, trust | GPS verification per customer address; audited bypass | Provable visits | Accountability | "See who visited, where, and who overrode the GPS." |
| 2 | Rep cash and stock leakage | Paper receipts, monthly reconciliation | Auto rep vault + warehouse; collections linked to orders & reversible | Cash and stock by rep | Reduced reconciliation disputes | "Every rep has their own stock and their own cash account." |
| 3 | Sales/accounting disagree | Re-keyed Excel | One transaction chain to ledger/GL | One truth | Faster close, fewer disputes | "Sales enters it once." |
| 4 | Managers see too much or too little | Shared Excel files | Territory scopes | Safe delegation | Confidentiality | "Cairo sees Cairo." |
| 5 | Unclear plan vs actual | Manual plans | Bulk plans with approval, copy, edit sessions | Plan adherence | Management control | "Plan a month in minutes." |
| 6 | Overselling / unknown batch location | Phone calls to warehouse | Live availability & lot tracking | Fewer cancelled orders | Customer trust | "The order checks live stock." |
| 7 | KPI arguments | Different Excel definitions | Single analytics service | Consistent KPIs | Decision quality | "One definition of a counted visit." |
| 8 | Messy migration | Retype | Excel importers with preview + error file | Faster onboarding | Lower adoption risk | "Bring your Excel." |
| 9 | Payroll/advance/custody tangles | Spreadsheets | Payroll with advance/custody offsets, linked to GL | One process | Fewer errors | "Payroll that knows about rep custody." |

*No revenue/cost/productivity percentages are claimed; none are evidenced.*

**Priority order for messaging:** 2 → 1 → 3 → 4 → 5 → 7 → 6 → 8 → 9.

---

## 7. Competitor & Market Positioning

> **Data quality warning:** sourced from a web search summary on 2026-12-15 (vendor pages via aggregators). Verify every price/claim on the vendor site before publishing. "Available/Not Available" below refers to **this product** (verified in code); competitor columns marked "Unknown" where I did not verify.

### 7.1 Competitor landscape

| Competitor | Target | Positioning | Pricing approach (as reported) | Strength | Weakness vs this product |
|---|---|---|---|---|---|
| **Veeva CRM** (not priced in sources) | Global pharma | Compliance-heavy life-sciences CRM | Enterprise/quote | Closed-loop marketing, compliance | Cost, complexity; no ERP/finance |
| **Synapse CRM** (Egypt) | Egyptian pharma field force | Local pharma CRM | Reported ~700–1,225 EGP/user/month (unverified) | Direct local competitor; mobile apps | Reported as CRM; ERP/finance depth **Unknown** |
| **MedicalRep, Fox Medical CRM, STS, NeoNile, Motivus (PC Power)** | Egypt/Gulf pharma | Field-force + CLM + sample tracking | Quote | Mobile apps, CLM e-detailing, fake-GPS detection claims | Finance/HR integration **Unknown** |
| **Odoo** + local partners | SMB–mid ERP | Modular ERP, strong in Egypt via partners (ETA e-invoicing add-ons) | Reported ~\$24.90 (Standard) / ~\$49 (Custom) per user/month | Accounting, inventory, ETA modules, ecosystem | Pharma field-force depth depends on third-party add-ons |
| **Zoho CRM** | SMB | Configurable CRM | Reported \$14–\$52 per user/month tiers | Integrations, price | No field-GPS ERP; Arabic UI limited in context |
| **HubSpot / Salesforce / Pipedrive / Bitrix24** | Marketing-led / enterprise / pipeline CRM | General B2B | Reported ~\$20–\$550 per user/month by tier | Brand, integrations | Not pharma-territory or Arabic-ERP; costly at rep scale |

### 7.2 Comparison (this product vs category)

| Dimension | This product | Pharma CRMs (Synapse etc.) | Odoo + partner | Generic CRM (HubSpot/Zoho) |
|---|---|---|---|---|
| GPS-verified visits | **Available** | Available (claimed) | Partially (add-ons) | Partially/Unknown |
| Territory (brick) scopes | **Available** | Available (claimed) | Partially | Partially |
| Orders/stock/batch-expiry | **Available** | Partially/Unknown | Available | Not Available |
| Rep cash vaults/custody | **Available** | Unknown | Partially (config) | Not Available |
| General ledger | **Available** (not activated for WEA) | Not Available/Unknown | Available | Not Available |
| HR/payroll | **Available** | Not Available | Available | Not Available |
| ETA e-invoicing | **Not Available** | Unknown | Available via local modules | Not Available |
| Offline mobile | **Not Available** (no PWA) | Available (claimed) | Partially | Partially |
| Native mobile app | **Unverified** (external wrapper) | Available | Available | Available |
| Public API / integrations | **Not Available** (session AJAX; notifications API only) | Unknown | Available | Available |
| Multi-tenant SaaS | **Not Available** | Available | Available | Available |
| CLM e-detailing | **Not Available** | Available (claimed) | Partially | Not Available |
| Arabic RTL | **Available** | Available | Available | Partially |
| Customization | Code-level only (Django) | Unknown | Strong (Studio/partners) | Strong |
| Reporting | **Available** (+PDF/Excel) | Available | Available | Available |
| Pricing clarity | **Not Available** (no model) | Public in some cases | Public | Public |

### 7.3 Final positioning
- **Realistic competition:** mid-size Egyptian health-product distributors who need *field control plus finance in one place*, and are priced out of or over-served by Veeva/Salesforce, and don't want to assemble Odoo + partner add-ons.
- **Underserved:** firms using Excel + a local accounting program with field reps (WEA's own profile).
- **Strategy:** **specialize** (Egyptian pharma/health distribution). Do not compete as a general CRM.
- **Emphasize:** integration, territory isolation, rep cash custody, Arabic, audited approvals.
- **Acknowledge:** no ETA e-invoicing, no offline, no public API, no multi-tenant SaaS, no CLM e-detailing, single-vendor risk.
- **Do not claim** to be better than Synapse/Odoo/Veeva; claim *different* (field + finance in one, built from a real distributor's workflow).

---

## 8. Product Demo Video Strategy

### 8.1 What to show (selection criteria: visual, provable, end-to-end)
1. Planned-visit bulk creation and approval (`/planned-visits/`)
2. Rep agenda → start visit with GPS check → questionnaire (`/agenda/`, `/visits/<pk>/`)
3. Sales order with live stock → collection into rep vault (`/sales/`, `/treasury/vaults/`)
4. Customer statement PDF (Arabic)
5. Manager dashboard + performance (`/home/`, `/performance/overview/`)
6. Role scope demonstration (login as Cairo vs Giza manager)
7. Excel import preview (`/contacts/import/`)

**Avoid:** HR payroll internals, GL journals line-by-line (except a brief reveal), Django admin, settings pages with long forms, anything using real WEA data.

### 8.2 Storyboard master (reused by A/B/C)

| Scene | Dur. | Purpose | Screen | Actions | Talking points | Business value | Transition |
|---|---|---|---|---|---|---|---|
| 1. The problem | 8 s | Hook | Title card / Excel+WhatsApp montage (stock footage or mock) | None | "Visits in WhatsApp, cash in Excel, nobody agrees." | Relatability | Cut to login |
| 2. Plan | 20 s | Management control | `/planned-visits/` | Filter by area/brick, select customers, set date, submit | "Plan a team's week by territory" | Planning speed | Switch to rep phone |
| 3. Visit | 25 s | Proof of visit | `/agenda/` → visit start | Start (GPS in range), answer outcome question, finish | "GPS-checked against the customer's own address" | Accountability | Same visit → order |
| 4. Order | 25 s | Field-to-sales | `sales_order_create` | Select customer, add products showing available stock | "Live stock by warehouse" | No overselling | Deliver order |
| 5. Collect | 20 s | Cash custody | `collection_create` → vault | Record collection; show vault balance | "Collected cash lands in the rep's own vault" | Cash accountability | Switch to accountant |
| 6. Ledger | 20 s | Finance trust | Customer account + PDF statement | Open statement PDF | "Balance updated; Arabic statement ready" | Fewer disputes | Switch to manager |
| 7. Dashboard | 25 s | Executive insight | `/home/` + `/performance/overview/` | Filter month/area; open sunburst | "Territory-level view of visits, orders, collections" | Visibility | Scope demo |
| 8. Scope | 20 s | Security | Login as another manager | Show list limited | "Cairo manager can't see Giza" | Trust | CTA |
| 9. CTA | 8 s | Conversion | Contact card | — | "Book a demo with your own Excel data" | Lead | End |

### 8.3 Versions

| Version | Length | Scenes | Notes |
|---|---|---|---|
| **A — Short marketing** | 45–60 s | 1, 3, 5, 7, 9 (compressed, 8–10 s each) | Vertical 9:16 captions in Arabic; no narration needed; GPS + vault + dashboard are the visual hits |
| **B — Standard** | 3–4 min | 1–9 | Arabic voice-over, English subtitles; zoom on balance/vault changes |
| **C — Sales demo** | 10–14 min | 1–9 + permission matrix (`roles/`), approvals hub, visit template builder, Excel import with error file, audit log, backups/hosting slide, HR attendance (1 min), GL auto-posting (1 min) | Customize with prospect's product names and territories; keep "what's not included" slide ready (ETA, offline, API) |

### 8.4 Recording recommendations
- **Data:** a **fictitious** distributor ("Nile Pharma Distribution") with 3 governorates (Cairo, Giza, Alexandria), ~8 reps, ~120 customers (pharmacies/doctors/hospitals), ~40 products with batches/expiries, a few visits per day for 4 weeks, collections, one overdue customer, one rep with a deficit vault. Avoid real WEA contact data, phone numbers, tax IDs (these are default values in `CompanyProfile` — **replace before recording**).
- **Environment:** a demo deployment with demo branding; `seed_activities` exists but seeded data realism is **Unverified** — review it first.
- **Visual prep needed:** replace the login page branding ("WEA PHARMA", `templates/accounts/login.html`); check the mobile layouts of agenda/start-visit/collection at 390 px; ensure GPS demo uses a simulated or real in-range location, not a bypass.
- **Production style:** Arabic narration, English captions, zoom on numbers, cursor highlight, 1080p, 30 fps; no background music with lyrics.

---

## 9. Landing Page Strategy & Content

### 9.1 Positioning
- **Positioning:** Pharma field-force & distribution management for Egypt.
- **Value proposition:** One Arabic system from the rep's verified visit to the accountant's ledger.
- **Audience:** Owners/GMs and sales directors of Egyptian pharma, supplement, and medical-supply distributors.
- **Primary conversion:** *Book a demo with your own data* (not "Start free trial" — there is no self-serve provisioning).
- **Language:** Arabic primary, English secondary. **Market:** Egypt [**assumed — requires owner confirmation**, §13].

### 9.2 Structure
1. Hero (headline, CTA, short product reel)
2. Problems (3 cards)
3. "How it works" — Plan → Visit → Order → Collect → Report
4. Core capabilities (6 tiles)
5. Territory control & security
6. Screenshots/video
7. Who it's for (industries)
8. Differentiators ("Built from a real distributor's workflow")
9. What's included in onboarding (Excel import, training)
10. FAQ (including honest limitations)
11. Request-a-demo form (pricing "on request")
12. Footer (contact; WhatsApp)

*No testimonials/case studies — none exist in evidence. Add only real ones.*

### 9.3 Copy (Arabic + English)

**Headline (AR):** من زيارة المندوب إلى دفتر الحسابات… في نظام واحد
**Headline (EN):** From the rep's visit to the accountant's ledger — one system.

**Supporting headline (AR):** نظام عربي لإدارة المبيعات الميدانية والتوزيع لشركات الأدوية والمكملات والمستلزمات الطبية.
**Supporting (EN):** Arabic field-sales and distribution management for pharma, supplement, and medical-supply companies.

**Hero description:** Verify every visit by GPS, take orders against live batch-level stock, collect cash into each rep's own vault, and see it all by territory. Every manager sees only their own area; every action is logged.

**Primary CTA:** احجز عرضاً بالبيانات الخاصة بشركتك / Book a demo with your own data
**Secondary CTA:** شاهد النظام في ٣ دقائق / Watch the 3-minute tour

**Feature headings & descriptions**
- **زيارات موثّقة بالـGPS / Verified visits** — Each visit is checked against the customer's saved address. Overrides need a specific permission and are recorded.
- **خطط الزيارات / Visit planning** — Create plans by governorate, brick, or customer list; approve, edit, and copy them.
- **طلبات على مخزون حيّ / Orders on live stock** — Availability by warehouse and batch before you confirm.
- **عهدة المندوب / Rep custody** — Each rep gets a warehouse and a cash vault; collections and reversals are traceable.
- **حسابات العملاء والموردين / Customer & vendor ledgers** — Balances, due-this-month, Arabic PDF statements.
- **صلاحيات حسب المنطقة / Territory permissions** — Own, brick, area, or all — set per role and module.
- **تقارير وأداء / Reports & performance** — One definition of a counted visit; export to Excel or PDF.

**Benefits (no numbers):** Know whether visits happened. See who holds the cash. Stop reconciling spreadsheets. Give each manager exactly their view.

**Industries:** Pharma & supplements · Medical supplies · Cosmetics with pharmacy channel · Health-product distribution.

**Differentiation:** "Designed around a working Egyptian pharma distributor — not translated from a foreign CRM." *(Only use if the owner confirms WEA is a reference customer/brand story.)*

**Final CTA:** Send us your customer list in Excel. We'll show you your reps, areas, and balances inside the system.

**FAQ (honest)**
1. *Is it cloud or on-premise?* — Each customer gets a private deployment; hosting options to be confirmed.
2. *Can we import our Excel data?* — Yes: contacts, products, categories, areas, warehouses, planned visits, stock, collections, vendor payments.
3. *Does it work offline?* — Not currently. *(Don't hide this.)*
4. *Does it support Egyptian e-invoicing (ETA)?* — Not currently.
5. *Does it have an Android/iOS app?* — The web app is responsive; a native wrapper with push notifications is supported on the server side — availability to be confirmed.
6. *Is our data separated from other companies?* — Yes, because each company runs its own deployment.
7. *Can we customize it?* — Yes, as paid custom work; scope-dependent.
8. *Who supports us?* — To be defined (§13).

### 9.4 Screenshots to capture (after demo-data prep)

| # | Page | Must show | Emphasis | Why |
|---|---|---|---|---|
| 1 | `/home/` | KPI cards + sunburst by governorate/brick | Charts, area filter | Executive credibility |
| 2 | `/planned-visits/` | Bulk selection drawer, filters, plan list | Territory filters | Control |
| 3 | `/visits/<pk>/` | GPS verification result, address snapshot, answers | GPS badge | Proof |
| 4 | `/agenda/` (mobile) | Today vs actual sections | Large start button | Rep simplicity |
| 5 | Sales order create | Available stock by warehouse | Stock column | Fewer overselling errors |
| 6 | Vault detail | Rep vault with transactions | Balance, reversal marker | Cash control |
| 7 | Customer statement PDF | Arabic RTL layout | Balances | Professionalism |
| 8 | `/performance/overview/` | Counted visits, working days, groups | Per-rep table | Management |
| 9 | Role settings | Scope matrix | OWN/BRICK/AREA/ALL | Security |
| 10 | Excel import preview | Row validation with errors | Error count | Migration confidence |

---

## 10. Marketing & Sales Strategy

### 10.1 Channel ranking (Egypt, B2B pharma distribution) [Hypothesis]

| Rank | Channel | Why / caution |
|---|---|---|
| 1 | **Direct outreach & referrals** (owner network, pharma distributors, accountants) | Small closed market; trust-driven |
| 2 | **WhatsApp Business** | Primary B2B channel in Egypt; use for demo booking |
| 3 | **LinkedIn** | Sales directors, GMs; Arabic+English posts |
| 4 | **Facebook (groups/pages), Instagram** | Local pharma business communities |
| 5 | **YouTube** (demo, Arabic tutorials) | Evergreen; supports SEO |
| 6 | **SEO / Arabic search** (e.g., "برنامج إدارة مندوبي الأدوية") | Medium-term |
| 7 | **Google Ads** | Narrow high-intent keywords only; test small |
| 8 | **Events/pharma expos, industry associations** | Valuable, expensive |

### 10.2 Content ideas (all tied to verified features)

**10 social posts:** (1) GPS-checked visit screenshot; (2) "Who holds your cash?" rep vault; (3) territory scopes; (4) counted-visit definition explainer; (5) planned vs actual; (6) Excel → system import preview; (7) customer statement PDF; (8) approval hub; (9) per-rep performance; (10) audit log "who changed this".
**5 short videos:** 30 s GPS visit · 30 s collection → vault · 30 s bulk visit plan · 30 s Arabic PDF statement · 30 s role-scope switch.
**5 educational pieces:** how to define a counted visit; rep custody reconciliation checklist; planning territories by brick; batch/expiry basics for distributors; moving from Excel without losing history.
**5 ad angles:** "Where is the rep cash?" · "Did the visit happen?" · "Cairo shouldn't see Giza" · "Excel won't tell you who's late" · "One number for sales and accounting".
**5 demo ideas:** day-in-the-life of a rep; month-end for an accountant; manager approves plan; owner's dashboard in 2 minutes; import your own file live.
**3 lead campaigns:** (1) "Excel health-check" — free review of the prospect's customer/visit spreadsheet; (2) "Territory map" — a free sample dashboard built from their area list; (3) webinar "Rep cash & stock accountability" with demo.

### 10.3 Sales process

| Stage | Action | Materials |
|---|---|---|
| Lead gen | Referrals, WhatsApp, LinkedIn | One-page overview, 45 s video |
| Initial contact | 15-min call | Discovery questionnaire |
| Discovery | Map their reps, areas, tools, Excel files | Discovery checklist; data request list |
| Presentation | 20-min walkthrough | Deck (Scene 2–7) |
| Custom demo | Their areas/products loaded from their Excel | Pre-loaded demo tenant |
| Proposal | Scope, hosting, per-user fees, onboarding | Proposal template; "what's not included" |
| Follow-up | Pilot with 3 reps | Pilot plan (2–4 weeks) |
| Closing | Contract, SLA, data ownership | Contract, backup policy |
| Onboarding | Import, role setup, training | Arabic training videos, checklists |

### 10.4 Objections

| Objection | Response (truthful) |
|---|---|
| We use Excel | Excel can't prove a visit or lock a collection. Import your files; keep exporting to Excel any time. |
| We already have a CRM | Does it also hold stock, rep cash, and ledger? If it does and works, we may not be the fit. If you maintain separate systems, we unify them. |
| Too expensive | Discuss in terms of per-active-user and replacing existing tools; pricing undefined today (§11). |
| Staff won't learn | Rep flow is agenda → start → answer → finish; Arabic UI. *Mobile usability must be validated in pilot.* |
| We need custom features | Possible as paid work; code-level change by the vendor team. Note: requires clear change-request policy (§13). |
| Data worries | Private deployment per customer; audit log; backups commands; credentials via env vars. **Be candid** that no 2FA exists and that production credential rotation is a tracked open item. |
| Need support | **Not defined yet** — must be settled before selling. |
| Don't want to migrate data | Importers cover core master data; historical transactions require reconstruction commands (`wea_import` refuses non-empty tables; historical import is WEA-specific tooling). |
| We need ETA e-invoicing / offline / API | Not available now. Say so. |

---

## 11. Pricing & Commercial Packaging

> No price is proposed. This section evaluates models.

### 11.1 Model evaluation

| Model | Fit | Why |
|---|---|---|
| Monthly/annual **subscription per customer deployment** | ✅ Best | Single-tenant → each customer has hosting/maintenance cost; subscription funds it |
| Per-user pricing | ✅ (as add-on) | Maps to reps; competitors price this way (Synapse, Odoo, Zoho) |
| Company-based flat tier | ✅ for owner-managed SMEs | Easier to sell than seat counting |
| One-time licence | ⚠ | Hard to maintain/patch private deployments; support burden |
| Setup/onboarding/migration fee | ✅ Required | Import, role design, training |
| Customization fees | ✅ | Code-level changes only |
| Hosting & maintenance fee | ✅ | Needed: MySQL, R2, backups |
| Enterprise custom | ⚠ | Only after scale validation |
| Multi-tenant SaaS pricing | ❌ now | Not architected |

### 11.2 Suggested package structure [Hypothesis — validate with prospects]

| Package | Included modules | Rationale |
|---|---|---|
| **Starter — Field & Sales** | contacts, activities, sales, catalog, reports, notifications | Fast value; no finance risk |
| **Professional — + Inventory & Cash** | + inventory, purchases, treasury | Rep custody & stock |
| **Business — + Accounting & HR** | + accounting, hr | Requires accountant sign-off & configuration |
| **Enterprise** | + custom scopes/workflows, SLA, custom reports | Case-by-case |

### 11.3 Prerequisites
1. Decide hosting model & who bears infra cost (§13).
2. Remove WEA defaults/branding; make company onboarding repeatable.
3. Define support/SLA, backup/restore guarantees, data-ownership terms.
4. Module gating (feature flags per deployment) is **Not verified** — tiering by module may require development or manual configuration (roles can hide modules but modules are all installed).
5. Accounting/HR packages need localisation validation (payroll rules were built for WEA).

---

## 12. Commercial Readiness Assessment

### 12.1 Overall verdict
**Ready for: a controlled pilot with a friendly customer, a managed, private deployment, and a founder-led sales demo. Not ready for: public self-serve SaaS, broad advertising, or a multi-company launch.**

### 12.2 Test health (verified by running)
On 2026-12-15 the full suite was run in isolation (`DB_ENGINE=sqlite python manage.py test`): **955 tests ran in ~12.2 min — 22 failures, 4 errors (~97% passing)**. This is slightly worse than the tracker baseline (804 tests: 21 failures + 4 errors on 2026-12-05) despite more tests. The one failure inspected (a settings-navigation-hub list assertion) looks like a stale test, but I did not triage the other failures, so their cause is **Unverified**. Implication: the suite is not green, which is an Important item before serious marketing; fix or retire stale tests first.

### 12.3 Findings

| # | Area | Finding | Class | Evidence | Commercial impact |
|---|---|---|---|---|---|
| 1 | Multi-tenancy | No tenant isolation; `CompanyProfile` singleton | **Critical blocker** for SaaS; fine for per-customer deployments | `master_data/models.py` | Determines the business model |
| 2 | Branding/defaults | WEA name, tax ID, phone, email defaults; login page "WEA PHARMA"; settings default to `projecting.pythonanywhere.com`; secret-key default guarded | **Critical blocker** before a second customer | `CompanyProfile`, `login.html`, `config/settings.py` L44–66 | Privacy/embarrassment risk |
| 3 | Credentials | `OPS-01` BLOCKED: production credential rotation and Git-history scrub pending | **Critical blocker** | `REMEDIATION_TRACKER`, `CREDENTIAL_ROTATION_AND_GIT_CLEANUP.md` | Security |
| 4 | Remediation backlog | 43 of 83 audit findings not started (incl. performance, search `PERF-02`, SEC-07/11–13) | **Important** before serious marketing | tracker | Stability at scale |
| 5 | Tests | See §12.2; stale `activities` tests documented | **Important** | tracker `TEST-01` | Regression risk |
| 6 | Accounting/HR activation | Open blockers 3–5; payroll built to WEA workbook | **Important** (don't sell as "turnkey") | `BLOCKERS_AND_DECISIONS` | Overpromise risk |
| 7 | ETA e-invoicing | Not present | **Important** for Egyptian accounting buyers | grep: none | Eliminates some buyers |
| 8 | Offline / PWA | Not present | **Important** for rural rep coverage | no service worker | Field reliability in poor coverage |
| 9 | Email/WhatsApp/SMS | None (only contact-method label) | Recommended | grep | Lower automation |
| 10 | Public API/tokens | None; notifications API only | Recommended | `docs/API_REFERENCE.md` | Integration deals |
| 11 | Authentication | Min password length 6; no 2FA/SSO; throttle only via cache | **Important** | `config/settings.py` L213 | Security posture |
| 12 | Onboarding/UX docs | No root README/user manual/training; Arabic only | **Important** | repo | Sales/support effort |
| 13 | Deployment | No Docker/CI; PythonAnywhere-oriented docs | Recommended | repo root | Repeatable installs |
| 14 | Backups | `db_backup`, `db_restore`, `db_verify_backup` commands exist; scheduling/off-site policy undefined | Important (policy) | `master_data/management/commands` | Trust |
| 15 | Mobile | 434 responsive utility usages; Capacitor app external; push needs Firebase | Important to validate | templates, notifications docs | Rep adoption |
| 16 | Samples | `VisitSampleItem` not wired to UI/stock | Optional (don't market) | `activities/models.py` L1204 | — |
| 17 | Dormant models | `CustomerCall`, `CoachingEvaluation`, `SalesTarget` | Optional | `reports/models.py` | Don't market |
| 18 | Notification gaps | 18 HR/accounting events unemitted | Recommended | `AUD-015` | Minor |
| 19 | Performance at scale | Unverified; `PERF-02` search partially done | Important to benchmark | tracker | Large customers |
| 20 | Strengths | Atomic services, audits, RBAC, tests, health endpoint (`/healthz/`), strict R2, HSTS, XSS fixes | — | tracker | — |

---

## 13. Missing Information & Business Decisions

| Item | Why it matters | Decisions depending on it | Clarify before launch |
|---|---|---|---|
| Official product name | Code says "WEA Pharma ERP" | Domain, brand, landing page | Choose a neutral commercial name; decide WEA's role |
| Target geography | Egypt assumed | Language, ETA, legal | Egypt only at launch? Gulf later? |
| Marketing language | Arabic primary assumed | Copy, video | AR first, EN second? |
| Customer size | Hypothesis 15–100 staff | ICP, pricing | Confirm |
| Hosting/SaaS vs self-hosted | Single-tenant architecture | Cost, pricing, support | Who hosts? Customer's server or yours? |
| Multi-tenancy strategy | Not implemented | SaaS viability | Per-customer deployments vs build tenancy |
| Pricing model | Undefined | Proposals | See §11 |
| Customization policy | Code-level | Contracts | Scope/rate/ownership of custom code |
| Support policy | Undefined | SLA | Hours, channels, response times |
| Onboarding process | Not documented | Sales cycle | Standard package/timeline |
| Data ownership & backup | Commands exist; policy absent | Contracts | Retention, off-site, restore SLA |
| Trial/demo | No self-serve | Funnel | Demo environment with synthetic data |
| Integrations | None except FCM/geocoding/R2 | Competitiveness | Prioritise ETA? WhatsApp? |
| Roadmap | Not documented | Positioning | 6–12 month roadmap |
| WEA as reference | Unknown | Testimonial/case study | Permission to use name/screens |
| IP/ownership | Unknown | Licensing | Who owns the code? |

---

## 14. Prioritized Action Plan [Recommendations — not implemented]

| Stage | Action | Priority | Reason / impact | Dependencies | Type |
|---|---|---|---|---|---|
| **1 Before marketing** | Decide business model (private deployments vs SaaS) | P0 | Everything else depends | Owner | Business |
| | Rotate credentials, scrub Git history (`OPS-01`) | P0 | Security | Ops access | Dev/ops |
| | Remove WEA defaults/branding; create "new company onboarding" checklist or command | P0 | Second customer readiness | Decision above | Dev |
| | Create synthetic demo dataset and demo environment | P0 | Enables videos/demos | — | Design/Dev |
| | Resolve failing tests / run full suite (§12.2) | P1 | Confidence | — | Dev |
| | Decide support, backup, data-ownership terms | P0 | Contract | Business | Business |
| | Write minimal user guide (Arabic) + root README | P1 | Onboarding | — | Docs |
| **2 Launch** | Landing page, 3 demo videos, 10 screenshots | P1 | Lead generation | Demo env | Design/Marketing |
| | Discovery questionnaire, proposal and one-pager | P1 | Sales process | Pricing decision | Marketing |
| | WhatsApp + LinkedIn outreach list | P1 | Pipeline | — | Marketing |
| **3 First customers** | 1–2 paid pilots (3 reps, 4 weeks), Excel import | P0 | Validation | Stage 1 | All |
| | Pilot success checklist; collect real testimonial (with consent) | P1 | Proof | Pilot | Marketing |
| | Benchmark with realistic data; fix top performance issues | P1 | Scale confidence | Pilot data | Dev |
| **4 Growth** | Evaluate ETA e-invoicing, offline/PWA, WhatsApp, public API by customer demand | P2 | Remove top objections | Feedback | Dev |
| | Add 2FA/password policy | P2 | Security posture | — | Dev |
| | Consider multi-tenancy only if >5–10 customers and costs justify | P3 | SaaS economics | Demand | Dev |

---

## 15. Final Prioritized Summary

1. **What exactly should we sell?** A managed, privately deployed Arabic **Pharma Field-Force & Distribution Management** system (visits + orders + stock + cash + ledgers), with onboarding/Excel migration. Accounting & HR as a second-phase add-on.
2. **Who first?** Egyptian pharma/supplement/medical-supply **distributors-manufacturers with 8–40 reps**, reached through the owner's own network and referrals.
3. **Why would they buy?** To prove visits happened, to know where rep cash and stock are, and to give managers territory-limited visibility without Excel reconciliation.
4. **Strongest selling points:** field-to-ledger integration; territory-scoped access; GPS-verified visits with audited overrides; rep custody (warehouse + vault); Arabic reporting/PDFs.
5. **What should the demo show?** Plan → GPS visit → order on live stock → collection into rep vault → statement PDF → dashboard → role-scope switch (§8).
6. **What should the landing page communicate?** *One system from the rep's visit to the accountant's ledger*, with honest limitations (no offline/ETA yet) and a "book a demo with your data" CTA.
7. **Before launching:** rotate credentials; strip WEA defaults; choose business/hosting model; support & backup terms; demo environment; test-suite green; Arabic user guide.
8. **Biggest commercial risks:** (a) single-tenant architecture → high per-customer cost; (b) missing ETA/offline/API vs local competitors; (c) accounting/HR not activated or validated outside WEA; (d) security/ops backlog (43 audit items open); (e) single-developer/vendor dependency and undefined support; (f) unverified performance at scale and mobile UX.

---

## Appendix A — Evidence index

| Topic | Location |
|---|---|
| Business rules | `AGENTS.md §C` (items 1–23) |
| Open blockers | `docs/BLOCKERS_AND_DECISIONS.md` |
| Audit status | `docs/REMEDIATION_TRACKER.md` |
| Scope engine | `accounts/scope_service.py` |
| GPS | `master_data/gps_utils.py`, `activities/models.py` |
| Settings & security | `config/settings.py` |
| Excel importers | `master_data/excel_importers.py` |
| PDFs | `master_data/pdf_views.py`, `sales/urls.py`, `purchases/urls.py` |
| Reports | `reports/visit_analytics.py`, `reports/section_registry.py`, migration `0004_seed_builtin_reports.py` |
| Single-tenant | `master_data/models.py` `CompanyProfile` (no tenant FK in any app) |
| Gaps (negative greps) | e-invoice/ETA, service worker/PWA, email/WhatsApp/SMS sending, REST tokens, Docker/CI: none found |

## Appendix B — Statistics (scan on 2026-12-15)
13 apps · ≈129 model classes · ~123k Python LOC (excl. migrations) · 150 HTML templates · 927 `test_` methods · 18 documentation files · 83 audit findings tracked (see §12).

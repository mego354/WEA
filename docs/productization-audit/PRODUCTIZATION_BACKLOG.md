# Productization Backlog — Actionable Prioritized Work Items

> **Companion to:** [`PRODUCTIZATION_AUDIT_REPORT.md`](PRODUCTIZATION_AUDIT_REPORT.md)
> **Purpose:** Engineering-ready backlog for Phase 2 implementation agents. Every item cites exact affected files, root evidence, business/technical impact, recommended fix, dependencies, complexity, and concrete acceptance criteria.
> **Priority Legend:**
> - **P0 (Critical):** Security, data integrity, broken core workflows, PII/data leaks, or blockers preventing safe independent deployment. **Mandatory before ANY commercial sale.**
> - **P1 (Commercial Readiness):** Essential productization, white-labeling, missing core ERP UI, packaging/module gating, clean-slate installation, and reliability. **Mandatory for First Commercial Release (v1.0).**
> - **P2 (Important Improvements):** Maintainability, performance, UX consistency, optional modularization, and commercial value amplifiers.
> - **P3 (Future Enhancements):** Nice-to-have ERP extensions, industry-specific add-ons, and third-party integrations.

---

## P0 — Critical (Blockers to Safe Deployment, Security & Data Integrity)

### `P0-01` — Purge Tracked Company Data & Real Legal PII from Git and Source Code
- **Category:** Security / Data Privacy / Commercial Delivery Blocker
- **Evidence:**
  - `git ls-files` tracks `"__حسابات WEA 2027_.xlsx"` (387 KB real financial/payroll workbook) and **86 files under `media/`** (customer invoices, sales order photos, 51 visit evidence photos, WEA product thumbnails).
  - `master_data/models.py:48-54`, `master_data/migrations/0001_initial.py:21-26`, and print templates (`templates/purchases/purchase_order_print.html:32-35`, `purchase_return_order_print.html:32-35`, `sales/sales_return_order_print.html:32-35`) hardcode WEA's real company name, commercial registry, tax ID, two phone numbers, street address, and email.
  - `master_data/models.py:544` & `migrations/0003`: legacy `@mandoby-app.iam.gserviceaccount.com` email.
  - `hr/management/commands/hr_bootstrap_employees.py:200-233, 349`: real branch street address & GPS coordinates.
  - `FINAL_RELEASE_READINESS_REPORT.md` & `docs/WEA_DATA_RESET_AND_REIMPORT_GUIDE.md` expose internal balances, customer codes, workstation paths, and credential-leak history.
- **Business Impact:** Delivering source code (Option B) or sharing repo clones leaks real customer/company financial & legal PII, creating severe legal/reputational liability; every fresh install inherits WEA's real tax ID and address.
- **Recommended Solution:**
  1. Remove `"__حسابات WEA 2027_.xlsx"`, all `media/*`, and internal WEA release reports from Git tracking; prepare a clean product release branch / `git-filter-repo` history purge before any external source delivery.
  2. Replace `CompanyProfile` model defaults and print template `|default:` fallbacks with neutral placeholders (`""` / `"اسم الشركة"`). Add a non-destructive data migration or clean-install template without breaking existing WEA DB rows.
  3. Move `master_data/wea_data/`, `master_data/wea_integration_service.py`, `wea_*`, `integrate_wea_data`, `reconstruct_wea_financials`, and `FROZEN_CONTACT_SERIALS = (6489,)` (`contacts/services.py:17`) out of the core product repo (or isolate behind an archived internal branch).
- **Affected Files:** `master_data/models.py`, `templates/{purchases,sales}/*_print.html`, `hr/management/commands/hr_bootstrap_employees.py`, `contacts/services.py`, `catalog/views.py:130` (auto-creating `'WEA'` category), `.gitignore`, Git history.
- **Dependencies:** None (first task!).
- **Complexity:** Medium | **Required for v1.0:** **YES**
- **Acceptance Criteria:** `git ls-files` contains zero `.xlsx` files, zero `media/` files, zero real phone/tax/CR/address strings; `grep` for WEA legal/contact identifiers returns 0 hits in product repo.

### `P0-02` — Fix Clean-Slate Production `migrate` Crash (`accounts.0005` / `0011` vs `setup_permissions`)
- **Category:** Deployment Blocker / Defect
- **Evidence:** `accounts/migrations/0005_seed_erp_permissions.py:6` and `accounts/migrations/0011_seed_phase2_permissions.py:6` call `call_command('setup_permissions', no_audit=True)`, while `accounts/management/commands/setup_permissions.py:53-62` raises `CommandError("SAFETY BLOCK")` whenever `DJANGO_ENV == 'production'`.
- **Business Impact:** Impossible to initialize a brand-new customer MySQL database in production with `DJANGO_ENV=production python manage.py migrate`.
- **Recommended Solution:** Detect migration execution context (or check if `Role.objects.exists()` / pass `allow_in_migration=True` or replace migration call with non-destructive `sync_permissions` + idempotent initial-only role seeding when 0 roles exist), keeping CLI `setup_permissions` blocked on populated production databases.
- **Affected Files:** `accounts/management/commands/setup_permissions.py`, `accounts/migrations/0005_seed_erp_permissions.py`, `accounts/migrations/0011_seed_phase2_permissions.py`.
- **Dependencies:** None.
- **Complexity:** Small | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Automated test proves `DJANGO_ENV=production python manage.py migrate` succeeds cleanly from an empty database without errors, while manually running `setup_permissions` on a populated production DB still fails closed.

### `P0-03` — Fix Expense Approval Threshold Bypass & Permissive Edit/Delete Fallbacks
- **Category:** Security / Internal Control Defect
- **Evidence:** `accounting/views.py:423` allows `accounting:expenses/create` (without `edit`) to call `expense_edit`, `accounting/views.py:561` allows `expenses/reverse` to call `expense_delete`, and `accounting/services.py:338-649` (`ExpenseService.update_expense`) never checks `AccountingSettings.require_expense_approval_above` on posted vouchers. Also `templates/accounting/expenses_list.html:246-256` leaks edit/delete buttons on mobile cards.
- **Business Impact:** Any user with `expenses/create` only can create a 1 EGP auto-posted voucher and immediately edit it to 100,000 EGP, draining vaults and bypassing manager approval completely.
- **Recommended Solution:** Restrict `expense_edit` strictly to `accounting:expenses/edit` (or allow `create` only on `draft`/`pending_approval` own vouchers), restrict `expense_delete` strictly to `accounting:expenses/delete`, enforce `require_expense_approval_above` inside `ExpenseService.update_expense` (reverting to `pending_approval` or blocking when non-approver exceeds threshold), and align mobile card checks with desktop `manageable_ids`.
- **Affected Files:** `accounting/views.py`, `accounting/services.py`, `templates/accounting/expenses_list.html`, `accounting/tests_*.py`.
- **Dependencies:** None.
- **Complexity:** Small | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Regression test verifies a `create`-only user cannot edit a posted expense above threshold (or edit posted expenses at all); `reverse`-only user receives 403 on `expense_delete`.

### `P0-04` — Prevent Silent CASCADE Destruction of Visits & Agreements on `contact_delete`
- **Category:** Data Integrity Defect
- **Evidence:** `contacts/views.py:1738-1741` assumes `ProtectedError` protects visits/agreements, but `activities.Visit.contact` (`activities/models.py:689`), `activities.Agreement.customer` (`activities/models.py:33`), and `activities.PlannedVisitItem.contact` (`activities/models.py:1182`) all declare `on_delete=models.CASCADE`.
- **Business Impact:** Deleting a customer with visit/agreement history (and no sales orders) permanently destroys field history, analytics, and audit evidence without warning.
- **Recommended Solution:** Change `on_delete=models.PROTECT` on `Visit.contact`, `Agreement.customer`, and `PlannedVisitItem.contact` via migration, AND add explicit pre-delete reference checks in `contact_delete` returning a clear Arabic message listing blocking related records (recommending deactivation `status='inactive'` instead).
- **Affected Files:** `activities/models.py`, new migration in `activities/migrations/`, `contacts/views.py`, `contacts/tests*.py`.
- **Dependencies:** None.
- **Complexity:** Small | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Attempting to delete a `Contact` with any `Visit`, `PlannedVisitItem`, or `Agreement` fails cleanly with a user-friendly message and preserves all records.

### `P0-05` — Fix Vault Transaction Manual Reversal Guard Holes
- **Category:** Financial Integrity Defect
- **Evidence:** `treasury/services.py:1484-1522` (`reverse_vault_transaction`) fails to block `expense_voucher_edit` (`accounting/services.py:506,521,546,568`), `vendor_payment_adjustment`, `vendor_payment_transfer_out`, `vendor_payment_transfer_in`, `collection_adjustment`, and `opening_balance`.
- **Business Impact:** A treasury user can manually reverse an edit/adjustment vault transaction independently of its parent Expense, Collection, or Vendor Payment — permanently desynchronizing Vault cash vs AR/AP subledger vs GL.
- **Recommended Solution:** Convert the blocklist in `reverse_vault_transaction` into an explicit **allowlist** of manually reversible `reference_type` values (`manual_deposit`, `manual_withdrawal`, `vault_zero_balance`, etc.) so any future service-managed reference type is protected by default!
- **Affected Files:** `treasury/services.py`, `treasury/tests*.py`.
- **Dependencies:** None.
- **Complexity:** Small | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Unit tests prove all 6 system-managed reference types are rejected with `ValidationError` by `reverse_vault_transaction`.

### `P0-06` — Fix Open Redirects, `visit_edit` Started-Visit Mutation, Logout CSRF & Password Reset Session Revocation
- **Category:** Security Defect Bundle
- **Evidence:**
  - 8 plan views in `activities/views.py` (`L1800, 2188, 4071, 4107, 4208, 4398, 4429, 4687`) redirect to unvalidated `POST['next']`/`HTTP_REFERER`.
  - `activities/views.py:3578` (`visit_edit` POST) allows mutating `'started'` visits (contradicting GET at `L3737`).
  - `accounts/views.py:157` (`logout_view`) accepts `GET`; `accounts/views.py:762` (`user_reset_password`) lacks `@require_POST` and omits `revoke_user_sessions(target_user)`.
  - `accounts/views.py:1148-1154, 1333-1340` save unvalidated POST `view_scope`/`manage_scope`; `accounts/views.py:424` boolean bug (`is_active=0` creates active user).
  - `master_data/list_search_api.py:298` allows `audit_logs` search without `@require_super_admin`.
  - `contacts/views.py:3062-3071` (`customers_search_api`) has uncapped/unvalidated `int(limit)`.
  - `activities/views.py:3120-3124` (`visit_check_duplicate_api`) allows cross-scope `owner_id` probing.
- **Business Impact:** Phishing via open redirects, hijacked active sessions surviving admin password reset, mid-visit tampering, DoS via `?limit=999999`, and RBAC bypass on audit log suggestions.
- **Recommended Solution:** Apply `url_has_allowed_host_and_scheme` helper across all redirects; block `status in ('started', 'finished', 'cancelled')` on `visit_edit` POST; enforce `@require_POST` on logout & password reset + call `revoke_user_sessions`; allowlist scope enums; clamp `limit` (`1..200`); gate `audit_logs` suggestions on `is_super_admin`; scope `owner_id` in duplicate check.
- **Affected Files:** `activities/views.py`, `accounts/views.py`, `master_data/list_search_api.py`, `contacts/views.py`, `templates/layouts/base.html` (POST logout form).
- **Dependencies:** None.
- **Complexity:** Medium | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Dedicated security regression test suite covers every item above (external `next=https://evil.com` ignored, POST logout required, reset password invalidates old session cookie, `?limit=abc` & `?limit=99999` safe).

### `P0-07` — Fix Accounting GL Integrity Bugs (EOS Imbalance, Opening Balance Advance Mismatch, Concurrent Installments, Backdated Dates)
- **Category:** Financial & Accounting Integrity Defect
- **Evidence:**
  1. `hr/payroll_service.py:3030-3142`: `EndOfServiceService` produces unbalanced JE (`DR > CR`) when `payroll_only` advances exist.
  2. `accounting/management/commands/accounting_init_opening_balances.py:239`: sums all advances instead of filtering `payout_mode='vault_disbursement'` (contradicting `reporting_service.py:495-500`).
  3. `treasury/services.py:693-736`: `record_vendor_payment` queries `VendorInstallment` without `select_for_update()`.
  4. `sales/services.py:1372, 3199`: `CustomerTransaction.transaction_date` stamps `now_dt.date()` instead of `order.order_date` (diverges from GL `entry_date`).
  5. `purchases/views.py:828-845`: `purchase_order_update_status_ajax` always raises `ValidationError` on `pending -> picked`/`settled`.
  6. `sales/models.py:456, 495` & `purchases/models.py:143, 487`: Line `tax_amount` ignores order-level `custom_discount_amount`.
  7. `purchases/services.py:1354-1495`: `picked` POs update `InventoryStock` with no GRNI GL accrual until invoiced.
- **Business Impact:** Crashed EOS settlements, out-of-balance Trial Balance vs subledgers on Day 1 cutover, double-settled vendor installments, tax overstatement on discounted invoices, and broken PO AJAX status transitions.
- **Recommended Solution:** Fix all 7 defects with unit/integration tests; add configurable GRNI clearing account (`2150`) or enforce simultaneous stock+financial policy clearly when `auto_post_operational_entries=True`; make order-discount tax behavior configurable (`SalesSettings.apply_tax_after_order_discount`, defaulting safely for legacy orders).
- **Affected Files:** `hr/payroll_service.py`, `accounting/management/commands/accounting_init_opening_balances.py`, `treasury/services.py`, `sales/services.py`, `sales/models.py`, `purchases/views.py`, `purchases/services.py`, `purchases/models.py`.
- **Dependencies:** None.
- **Complexity:** Large | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Zero variance on 6-account subledger reconciliation across sales/purchases/returns/collections/payments/advances/payroll/EOS; backdated SO subledger date == GL `entry_date`; discounted invoice tax matches Egyptian VAT rules.

### `P0-08` — Fix Notification Dedupe Drop Bug & `PushDeliveryAttempt` Unbounded Growth
- **Category:** Reliability Defect
- **Evidence:** `notifications/hooks.py:157-163` reuses `f"audit:{action_type}:{record_id}"` across 90 days (silently dropping 2nd+ edits/approvals/toggles on the same record); `notifications/services.py:752-755` (`prune_old_notifications`) never prunes `PushDeliveryAttempt` rows.
- **Business Impact:** Managers stop receiving notifications after the first edit or approval of any order, collection, visit, or user; `PushDeliveryAttempt` JSON payloads grow database size indefinitely.
- **Recommended Solution:** Append `:log{log_entry.pk}` (or short-window timestamp bucket) to repeatable audit `dedupe_key`s; extend `prune_old_notifications` to prune terminal `PushDeliveryAttempt` rows older than configurable retention days.
- **Affected Files:** `notifications/hooks.py`, `notifications/services.py`, `notifications/tests.py`.
- **Dependencies:** None.
- **Complexity:** Small | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Editing the same `SalesOrder` twice emits 2 distinct notifications; `prune_old_notifications` deletes aged `PushDeliveryAttempt` rows.

### `P0-09` — Enforce MySQL-Safe Concurrency & Sequence Locking (`unique_open_visit_per_owner`, `serial_num`, `entry_number`)
- **Category:** Database Integrity / MySQL Portability
- **Evidence:** `config/settings.py:192` silences `models.W036` because MySQL drops all 3 partial `UniqueConstraint(condition=...)` constraints (`Visit`, `VisitTemplateQuestion`, `VisitPlanEditRequest`). Non-locked `Max('serial_num') + 1` in `Contact.save`, `Visit.save`, `Agreement.save`, `VisitPlan.save`; gap-lock race in `_next_entry_number` / `_next_doc_number`.
- **Business Impact:** Duplicate open visits or `IntegrityError` crashes under concurrent load on production MySQL.
- **Recommended Solution:** Add a centralized DB-backed `DocumentSequence` table with `select_for_update()` for serial/document numbers (also solving configurable customer numbering prefixes like `INV-2027-0001`!), and add a MySQL-compatible nullable generated/sentinel column (`open_visit_owner_id`, NULL when closed, `owner_id` when `status='started' AND ended_at IS NULL`) with a standard MySQL `UNIQUE` index!
- **Affected Files:** `master_data/models.py` (new `DocumentSequence`), `activities/models.py`, `contacts/models.py`, `accounting/posting_service.py`, `accounting/services.py`, `sales/models.py`, `purchases/models.py`, `treasury/models.py`.
- **Dependencies:** None.
- **Complexity:** Medium | **Required for v1.0:** **YES**
- **Acceptance Criteria:** MySQL enforces single open visit at DB index level; concurrent document creation produces unique sequential numbers with zero `IntegrityError`.

---

## P1 — Required for Commercial Readiness (v1.0 Reusable Product)

### `P1-01` — Complete White-Labeling, Branding, Dynamic Currency & CSS Theme Tokens
- **Category:** Productization Architecture (Core)
- **Evidence:**
  - `templates/layouts/base.html`, `templates/accounts/login.html`, `templates/admin/base_site.html`, `config/urls.py:27-29` hardcode `WEA Pharma ERP`, `W` monogram, `عربي (EGP)`, `© 2026 WEA Pharma`.
  - `company.currency` is used in **0/170 templates** while `ج.م` is hardcoded **904 times across 154 files** (441 in 79 templates).
  - `#27bebe` is hardcoded **1,150 times across 106 files**.
  - Export filenames hardcode `WEA_*` across `accounting`, `hr`, `master_data`; `accounts/views.py:106` hardcodes `@wea.com`; `accounts/services.py:269` hardcodes `historical_archive@wea.com`; JS storage keys use `wea_*`.
- **Recommended Solution:**
  1. Extend `CompanyProfile` with `short_name`, `tagline`, `currency_symbol` (e.g., `ج.م` / `ر.س` / `$`), `primary_color` (`#27bebe` default), `login_domain_suffix` (optional), `export_prefix`, `country_code` (default `EG`), `phone_country_code` (`+20`), `week_start_day` (`Saturday`), `default_timezone` (`Africa/Cairo`), `show_powered_by`.
  2. Inject CSS custom properties (`--brand-primary`, `--brand-50..900`) from `CompanyProfile` in `base.html`/`login.html` and replace hardcoded `#27bebe` with `var(--brand-primary)` / Tailwind `brand-*` classes.
  3. Add template tag `{% money amount %}` / `company_currency_symbol` and Python helper `format_currency(amount)` replacing all 904 hardcoded `ج.م` / `EGP` strings.
  4. Wire `CompanyProfile.company_name`, `logo`, and `tagline` into `base.html`, `login.html`, `admin/base_site.html`, `config/urls.py`, PDF/Excel builders, and notification test titles.
- **Affected Files:** `master_data/models.py`, `master_data/context_processors.py`, `master_data/templatetags/erp_tags.py`, `templates/layouts/base.html`, `templates/accounts/login.html`, `templates/admin/base_site.html`, `templates/settings/branding_settings.html`, `config/urls.py`, `accounts/views.py`, `accounts/services.py`, ~100 templates & services.
- **Dependencies:** `P0-01`.
- **Complexity:** Large | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Changing `CompanyProfile` name, logo, currency symbol (`ر.س`), and primary color (`#1d4ed8`) immediately rebrands login, sidebar, admin, invoices, PDF/Excel exports, and notifications with zero occurrences of `WEA`, `ج.م`, or `#27bebe` remaining.

### `P1-02` — Configurable Module Enablement / Feature-Flag Layer (`EnabledModules`)
- **Category:** Productization Architecture (Commercial Packaging)
- **Evidence:** AST import analysis proves all 13 Django apps have circular code/FK imports (`master_data` imports 12 apps, `accounts` imports 11 apps, `hr` imports `sales`/`inventory`/`treasury`/`accounting`). Currently **0 module-gating mechanisms** exist (`can_user_access_module` checks only role permissions).
- **Recommended Solution:** Do **NOT** break the monolith into separate installable Django packages (risks circular migration hell). Instead, implement a **Server-Side Product Configuration / Module Entitlement Layer**:
  1. Add `ProductModuleConfig` (or env/signed-config + DB `ModuleSettings` singleton) defining enabled modules: `core` (always on), `crm_contacts`, `field_activities`, `catalog`, `inventory`, `sales`, `purchases`, `treasury`, `accounting`, `hr`, `reports`, `push_notifications` + industry profile toggles (`enable_pharma_fields` for `specialty`/`is_kol`/`HH..LL`/`detailing`, `enable_batch_expiry`).
  2. Enforce module enablement centrally in: (a) Middleware/URL decorator (`@require_module('hr')` returning 404/module-disabled page), (b) `can_user_access_module()` & sidebar nav, (c) `/home/` KPI cards & sunbursts, (d) `contacts/detail_service.py` & `timeline_service.py` tabs, (e) Role Settings permission & notification rule matrices (hide disabled modules' permissions/events!), (f) `hr/services.py` offboarding & `target_service.py` (gracefully skip `sales`/`inventory` checks when disabled).
- **Affected Files:** `master_data/models.py`, `master_data/module_registry.py` (new), `accounts/permissions.py`, `templates/layouts/base.html`, `master_data/views.py` (`home_view`), `contacts/detail_service.py`, `contacts/timeline_service.py`, `hr/services.py`, `hr/target_service.py`, `notifications/services.py`.
- **Dependencies:** None.
- **Complexity:** Large | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Deploying a "CRM + Sales + Inventory" package with `hr=False, accounting=False, field_activities=False` hides all disabled menus/tabs/permissions/dashboard cards, returns 404 on direct `/hr/*`, `/finance/*`, `/visits/*` URLs, and runs zero errors across all enabled workflows.

### `P1-03` — Restore Accounting Web UI (COA, Manual Journal Entries, Fiscal Periods, Financial Statements)
- **Category:** Missing Commercial Feature (High Commercial Impact)
- **Evidence:** `accounting/views.py:665-685` unconditionally 302-redirects `/finance/statements/` to `/finance/dashboard/`; `FinancialReportingService` (1,234L) is completely unreachable; COA (`Account`), Manual Journal Entries (`JournalEntry`), Fiscal Periods (`close_period`/`reopen_period`), `RevenueVoucher`, and `VendorBill` have ZERO web UI (and `JournalEntryAdmin` is read-only!).
- **Recommended Solution:**
  1. Restore `/finance/statements/` UI tabs (behind `accounting:reports/view`) rendering the already-built `FinancialReportingService` reports: Trial Balance, GL Monthly P&L, Balance Sheet, Cash Flow Statement, Subledger Reconciliation (6 accounts), plus a new **Account Ledger (كشف حساب أستاذ)** drill-down view, all with HTML/PDF/Excel parity.
  2. Build minimal, clean ERP UI views for: Chart of Accounts tree/CRUD, Manual Journal Entry create/draft/post/reverse, Fiscal Year/Period management + Year-End Closing entry wizard (`3200` Retained Earnings), and `AccountingSettings` GL account mapping + `cutover_date` editor.
  3. Either wire UI for `RevenueVoucher`, `VendorBill`, and `accrued` expense settlement OR clearly gate them as `accounting_full_gl` features so dead code doesn't confuse customers.
  4. Remove or implement dead `accounting:cashflow/view` permission and dead `payroll_expense_presentation` setting.
- **Affected Files:** `accounting/urls.py`, `accounting/views.py`, `accounting/views_dashboard.py`, `accounting/reporting_service.py`, `accounting/posting_service.py`, `templates/accounting/*`, `templates/layouts/base.html`.
- **Dependencies:** `P0-03`, `P0-07`.
- **Complexity:** Very Large | **Required for v1.0:** **YES** (for any package selling Accounting)
- **Acceptance Criteria:** Accountant can view/export Trial Balance, P&L, Balance Sheet, Cash Flow, Account Ledger, and Subledger Reconciliation in UI; can create/post/reverse a balanced manual JE; can close a fiscal period and close a fiscal year.

### `P1-04` — Independent Deployment, Containerization, Pluggable Storage & Clean-Slate Bootstrap Wizard
- **Category:** Deployment & Onboarding Architecture
- **Evidence:**
  - `config/settings.py` hardcodes PythonAnywhere defaults (`Projecting$WEA`, `projecting.pythonanywhere.com`), crashes in production without Cloudflare R2 (`L217-226`), rejects PostgreSQL, defines no `CACHES` backend (`LocMemCache` only), no WhiteNoise/cache-busting.
  - `db_deploy_check.py:55-67` fails production checks without Firebase FCM.
  - `pdf_core.py:85-95` depends on OS fonts (breaks Arabic PDFs in minimal Linux/Docker).
  - `master_data/db_ops/backup.py:114` breaks on MariaDB (`--set-gtid-purged=OFF`).
  - Zero `Dockerfile`, `docker-compose.yml`, Nginx/Gunicorn/systemd templates, or `bootstrap_company` onboarding CLI/wizard.
- **Recommended Solution:**
  1. Refactor `config/settings.py`: remove all `Projecting`/`WEA`/`PythonAnywhere` defaults; support pluggable `MEDIA_STORAGE_MODE` (`r2`, `s3`, `local_protected`); make Firebase FCM strictly optional (`ENABLE_PUSH_NOTIFICATIONS=False` default); support `DB_ENGINE` in (`mysql`, `mariadb`, `postgresql`, `sqlite`); configure env-driven `CACHES` (Redis or Django DB cache) and `TIME_ZONE`/`LANGUAGE_CODE`; add WhiteNoise (`CompressedManifestStaticFilesStorage`) option.
  2. Bundle open-licensed Arabic TTF fonts (`Cairo` / `DejaVuSans` / `NotoSansArabic`) in `static/fonts/` and load them first in `pdf_core.py`.
  3. Create idempotent `python manage.py bootstrap_company` CLI + first-login Setup Wizard (company identity, currency, timezone, enabled modules, industry preset, initial SuperAdmin, COA seed, optional areas/classifications).
  4. Provide production-ready `Dockerfile`, `docker-compose.yml` (App + MySQL/MariaDB + Redis + Nginx + Cron sidecar for `process_push_queue`, `finalize_meeting_attendance`, `hr_detect_absences`), generic `scripts/deploy.sh` & `scripts/backup.sh` (auto-detecting MySQL vs MariaDB).
- **Affected Files:** `config/settings.py`, `master_data/pdf_core.py`, `master_data/db_ops/backup.py`, `master_data/db_ops/safety.py`, `master_data/management/commands/db_deploy_check.py`, `master_data/management/commands/bootstrap_company.py` (new), `Dockerfile` (new), `docker-compose.yml` (new), `.env.example` (new), `scripts/deploy.sh` (new).
- **Dependencies:** `P0-01`, `P0-02`.
- **Complexity:** Large | **Required for v1.0:** **YES**
- **Acceptance Criteria:** A fresh customer instance boots from zero via `docker compose up` + `bootstrap_company` in <5 minutes on Linux without R2 or Firebase, renders Arabic PDFs cleanly, and passes `db_deploy_check`.

### `P1-05` — Replace Tailwind Play CDN & External CDNs with Local Compiled Assets
- **Category:** Frontend Reliability & Performance
- **Evidence:** `templates/layouts/base.html:9-16,356-357`, `login.html`, and 4 print templates load Tailwind Play CDN (`cdn.tailwindcss.com`), Google Fonts (`Cairo`), Material Symbols, and Leaflet 1.9.4 exclusively from third-party CDNs on every page.
- **Recommended Solution:** Introduce a minimal build step (`package.json` + standalone Tailwind CLI outputting `static/css/app.min.css`), self-host `Cairo` woff2 + `Material Symbols` woff2 in `static/fonts/`, and vendor `leaflet.min.js`/`css` locally (loaded only on map-enabled pages via `{% block extra_head %}`).
- **Affected Files:** `templates/layouts/base.html`, `templates/accounts/login.html`, `templates/admin/base_site.html`, `templates/{sales,purchases}/*_print.html`, `static/css/*`, `static/fonts/*`, `static/libs/leaflet/*`.
- **Dependencies:** `P1-01`.
- **Complexity:** Medium | **Required for v1.0:** **YES**
- **Acceptance Criteria:** App renders identically with zero external CDN requests when internet access is blocked (except optional live map tiles).

### `P1-06` — Decouple Pharma-Specific Hardcoding & Industry Presets
- **Category:** Productization / Multi-Industry Compatibility
- **Evidence:**
  - `activities/models.py:293-329` (`VisitTemplate.is_product_detailing_supported`) overrides the DB boolean flag with hardcoded Arabic/English pharma strings (`dr`/`pharmacy`/`طبيب`/`صيدلية`).
  - `activities/models.py:249-260` (`is_contact_eligible`) infers account types from pharma prefixes.
  - `accounts/models.py:25` & `setup_permissions.py` hardcode `medical_rep` (`مندوب دعاية طبية`) as a system role; `notifications/registry.py` hardcodes role names in 39 places.
  - `master_data/classification_service.py` seeds only medical specialties & healthcare account types.
  - `hr/models.py:12` hardcodes Egypt 14-digit NID regex (`^[23]\d{13}$`); `master_data/views.py:1311-1474` locks geocoding to Egypt.
- **Recommended Solution:** Make `VisitTemplate.enable_product_detailing` strictly honor the DB boolean; replace hardcoded `medical_rep` role-name checks with `Role.is_rep` / permissions; create selectable industry seed presets (`pharma_distribution`, `general_wholesale`, `retail_trading`, `services_b2b`) for `ContactSpecialty`, `ContactAccountType`, `AccountTypeReportGroup`, and `VisitTemplate`; make NID validation regex and geocoding country code configurable in `HRSettings`/`CompanyProfile`.
- **Affected Files:** `activities/models.py`, `accounts/models.py`, `accounts/permissions.py`, `accounts/management/commands/setup_permissions.py`, `master_data/classification_service.py`, `master_data/views.py`, `hr/models.py`.
- **Dependencies:** `P1-02`.
- **Complexity:** Medium | **Required for v1.0:** **YES**
- **Acceptance Criteria:** A non-pharma trading company can initialize with `general_wholesale` preset seeing "العملاء" / "المناديب" / generic business types, zero medical specialties, and functional visit product presentation toggled solely by DB flag.

### `P1-07` — Add Core Commercial ERP Reports & Fix Sales Report Status Discrepancy
- **Category:** Commercial Readiness / Defect
- **Evidence:** `reports/` has ZERO Inventory, Purchase, Profitability/Margin, AR/AP Aging, or HR reports (62% of sections are pharma visit detailing); `reports/services.py:278` & `build_financial_per_rep_breakdown` count pending Sales Orders while `_handle_sales_and_returns` counts only `delivered`/`invoiced`; `reports/services.py:72` hardcodes Fri/Sat weekend.
- **Recommended Solution:**
  1. Align Sales Order status filter consistently across Performance Overview, `financial_per_rep_statistics`, and `sales_and_returns` (clearly distinguishing "Posted/Invoiced Sales" vs "Pending Orders").
  2. Read working days/weekends from `HRSettings.weekend_days` instead of hardcoded `(4, 5)`.
  3. Add 5 essential generic ERP report sections/built-ins to `reports/section_registry.py`: (a) Inventory Valuation & Low-Stock / Lot-Expiry Report, (b) Sales & Margin by Product / Category / Customer, (c) AR & AP Aging Buckets (0–30 / 31–60 / 61–90 / 90+), (d) Purchases & Vendor Spend Summary, (e) HR Attendance & Payroll Cost Summary.
- **Affected Files:** `reports/services.py`, `reports/section_registry.py`, `reports/filter_registry.py`, `reports/migrations/`.
- **Dependencies:** `P1-02`.
- **Complexity:** Large | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Non-pharma trading customers get complete Inventory, Aging, Purchases, and Margin reports with HTML/PDF/Excel parity; sales totals reconcile 100% across all report sections.

### `P1-08` — Fix High-Impact Operational Defects (Lot Deduction on Sales, Credit Limit Enforcement, Unwired Settings, UDF Save, Importers)
- **Category:** Business Workflow Integrity
- **Evidence:**
  1. `InventoryLot` is never deducted on `SalesOrder` (`SalesOrderItem` lacks lot/batch/expiry; zero FEFO/expiry check; zero lot UI).
  2. `CustomerAccount.credit_limit` is never enforced in `SalesOrderService` (unlike `VendorAccount.credit_limit` in Purchases).
  3. `contacts/views.py:791-817`: UDF `custom_values` save path broken (`ContactFieldSetting` unimported & uncalled).
  4. `contacts/timeline_service.py:249`: wrong `ApprovalAuditLog` actions hide visit rejections.
  5. `hr/attendance_service.py:1968`: `detect_absences_for_date` checks non-existent `employment_end_date` instead of `leaving_date`.
  6. `master_data/excel_importers.py`: `'check'` vs `'cheque'` mismatch + blank-code `IntegrityError` crashes.
  7. `master_data/breadcrumbs.py`: 4 unregistered perm codenames + 5 mismatched URL names.
  8. `treasury`: `'wallet'` vault type broken in UI/export/admin; `bank_name`/`iban`/`gl_account` missing from UI.
  9. 18 dead boolean settings in `SalesSettings`/`PurchaseSettings`/`LocationSettings`/`CompanyProfile` & dead `HRSettings.allow_visit_attendance_sync`.
- **Recommended Solution:** Implement lot/FEFO selection (when `CompanyProfile.use_batch_number=True`) + Stock Lots UI tab; add configurable `SalesSettings.enforce_customer_credit_limit` check; fix UDF save, timeline actions, absence `leaving_date`, Excel importers, breadcrumbs, and wallet vault UI; remove or explicitly wire all 18 dead settings flags so customers never toggle settings that do nothing!
- **Affected Files:** `sales/models.py`, `sales/services.py`, `inventory/services.py`, `templates/inventory/stock_list.html`, `contacts/views.py`, `contacts/timeline_service.py`, `hr/attendance_service.py`, `master_data/excel_importers.py`, `master_data/breadcrumbs.py`, `treasury/views.py`, `templates/treasury/vault_form.html`.
- **Dependencies:** `P0-07`.
- **Complexity:** Very Large | **Required for v1.0:** **YES** (credit limit, UDF, importers, breadcrumbs, dead settings cleanup); Lot/FEFO mandatory for Pharma/FMCG packages.
- **Acceptance Criteria:** Every visible setting toggle has real verified behavior; UDF fields save/display cleanly; FEFO deducts lots on Sales Orders when batch mode is enabled; credit limit blocks/warns per setting.

### `P1-09` — Clean Documentation Set & Commercial License / Delivery Packaging
- **Category:** Commercial Readiness
- **Evidence:** All 14 `docs/` files have contradictions (see Report §3) and WEA/PythonAnywhere specifics; no customer User Manual, Admin Guide, or generic Installation Guide exists; no license-key/deployment-manifest mechanism for Option A (no source) or clean export script for Option B (with source).
- **Recommended Solution:**
  1. Reconcile & rewrite core technical docs (`ARCHITECTURE`, `AUTHORIZATION`, `BUSINESS_LOGIC`, `API_REFERENCE`, `DEPLOYMENT`, `TESTING`, `UI_UX_GUIDE`) to match actual code with zero WEA specifics.
  2. Author Arabic User Guide + Admin/Deployment Guide.
  3. Create automated `scripts/build_customer_release.py` (verifies zero WEA files/PII/tests/internal docs before exporting source package or building obfuscated/containerized image).
- **Affected Files:** `docs/*`, `scripts/build_customer_release.py` (new).
- **Dependencies:** `P0-01`, `P1-01`..`P1-06`.
- **Complexity:** Medium | **Required for v1.0:** **YES**
- **Acceptance Criteria:** Release build script fails automatically if any WEA marker, `.xlsx`, `media/`, `.env`, or internal doc is present; fresh team member can deploy solely from `docs/DEPLOYMENT.md`.

---

## P2 — Important Improvements (Maintainability, Performance, UX & Commercial Value)

| ID | Title | Evidence & Affected Files | Complexity | Business / Technical Value |
|---|---|---|---|---|
| `P2-01` | **Wire Catalog Price Lists, Volume Discount Tiers & Multi-UOM Conversion** | `catalog/models.py:67-92` (`ProductVolumeDiscountTier`, `ProductPriceList`, `packing_boxes/cartons` are unwired). Wire into `sales/services.py` & `purchases/services.py`. | Large | Unlocks wholesale tiered pricing, customer-segment price lists, and carton/box/strip conversions. |
| `P2-02` | **Implement Quotations / Proforma Invoices & Partial Deliveries/Receipts** | Missing from `sales/` & `purchases/`. Add `SalesQuotation` (converts to `SalesOrder`) and partial delivery/receipt tracking. | Large | Major B2B wholesale & trading expectation (currently orders deliver 100% all-or-nothing). |
| `P2-03` | **Fix Top Performance Bottlenecks (N+1 & In-Memory Pagination)** | `accounting/dashboard_service.py:1003` (N+1 customer scope), `hr/payroll_service.py:1712` (N+1 payroll generation), `reports/views_reports.py:101` (in-memory pagination), `reports/visit_analytics.py:1532` (O(R×C) loop), `purchases/views.py:698` (full vendor tx load), `accounts/services.py:287` (session scan), `posting_service.py:109` (seed probe on GET), `notifications/services.py:259` (O(U) recipient loop). | Large | Scales smoothly from 20 users / 5k records to 500+ users / 500k+ records. |
| `P2-04` | **Add Double-Submit Idempotency Across All Financial Mutations** | Currently only `inventory_memo_create` & `vendor_payment_create` have tokens; missing on `collection_create`, `vault_deposit/withdraw/transfer`, `sales_order_create`, `purchase_order_create`, `expense_create`. | Small | Eliminates duplicate collections/orders on flaky Egyptian mobile networks. |
| `P2-05` | **Egyptian Payroll Statutory Engine (Income Tax + Social Insurance) & EOS Web UI** | `hr/models.py:458,1430` (flat manual insurance only, zero income tax); `EndOfServiceSettlement` has no UI. | Large | High-value upgrade for Egyptian SMEs with 20+ formal insured employees. |
| `P2-06` | **Cheque Lifecycle (PDC / Under-Collection / Bounced) & Bank Reconciliation** | `sales`/`treasury` treat `payment_method='cheque'` as instant cash; `VaultReconciliation` dropped in `accounting.0003`. | Large | Critical for B2B wholesale companies dealing heavily in post-dated cheques. |
| `P2-07` | **Refactor Giant Monolithic View/Service Files & Introduce Django Forms** | `activities/views.py` (6,164L), `hr/views.py` (3,781L), `sales/views.py` (3,607L), `contacts/views.py` (3,206L), `hr/views_settings.py` (1,406L) — zero `forms.py` in `contacts`, `sales`, `purchases`, `treasury`, `accounting`, `hr`, `accounts`. | Very Large | Dramatically lowers maintenance & bug rate across future upgrades. |
| `P2-08` | **UI/UX Consolidation (Unified Design Tokens, Mobile Cards & Terminology)** | Unify older `#27bebe`/inline-`<style>` templates with newer Tailwind tokens; standardize `الخزنة` vs `الخزينة`, `المخزن` vs `المستودع`, `أمر بيع` vs `طلب بيع`; remove orphan `detail_action_menu.html`; standardize date/number formatting. | Medium | Makes the entire ERP look and feel like one cohesive modern product. |
| `P2-09` | **QA Hardening: Clean-Install Test Suite, MySQL CI Pipeline & Frontend JS Tests** | Zero clean-install smoke test; zero CI workflow; MySQL vs SQLite parity untested; 12/15 JS files (including `smart_select.js` & `notifications_client.js`) untested; fix existing failing Django tests discovered in audit! | Medium | Prevents shipping regressions to paying customer installations. |
| `P2-10` | **Remove Orphan/Dead Models & Fix Minor Audit/Admin Drift** | Remove or retire `reports.{SalesTarget,CustomerCall,CoachingEvaluation}`, `master_data.{TicketType,ApprovalRequestType,DataSyncConfig,AgreementType}`, `User.{bypass_location_verification,has_custom_permissions}`; fix `SecurityAuditLog.ACTION_CHOICES`, `ProtectedMasterAdminMixin.response_delete`, `AgreementAdmin.mark_as_approved`, `seed_activities.py`, `VisitSampleItem`/`VisitExpense` UI decision, UTC `timezone.now().date()` -> `localdate()` in `activities/`. | Medium | Eliminates confusing dead UI/admin artifacts and subtle timezone/audit bugs. |

---

## P3 — Future Enhancements (Market Expansion & Vertical Add-Ons)

| ID | Title | Target Industries | Complexity | Notes |
|---|---|---|---|---|
| `P3-01` | **Egyptian ETA E-Invoicing & E-Receipt Integration** | All Egyptian B2B/B2C companies | Very Large | Requires ETA API v1.0 signing (USB token/HSM), GPC/GS1 item codes, WHT (1%/3%/5%), QR code on invoices. Strong local selling point. |
| `P3-02` | **Full i18n (Arabic RTL + English LTR Switcher)** | Multinationals, Gulf/MENA expansion | Very Large | Currently 0% i18n (1 `{% trans %}` tag). Needs `LocaleMiddleware`, `.po` catalogs, mirrored RTL/LTR CSS. |
| `P3-03` | **Multi-Currency & FX Gain/Loss Engine** | Import/Export, Trading, Gulf | Very Large | Add `Currency`, `ExchangeRate`, foreign-currency orders/vaults, realized/unrealized FX JEs. |
| `P3-04` | **Point of Sale (POS) & Barcode Scanning UI** | Retail, Pharmacies, Supermarkets | Very Large | Fast cashier screen, barcode scanner input, shift open/close Z-reports, thermal 80mm receipt printer. |
| `P3-05` | **Fixed Assets, Depreciation, Cost Centers & Budgets** | Medium/Large Enterprises | Large | Extends existing `accounting` GL & `JournalEntryLine` dimensions. |
| `P3-06` | **Manufacturing / Light Assembly (BOM & Work Orders)** | Factories, Pharma/Cosmetics Packaging | Very Large | Completely absent today; only pursue if targeting manufacturers. |
| `P3-07` | **Token/JWT REST API & Offline-First Mobile Sync** | Field Force in low-connectivity areas | Very Large | Replace session+CSRF-only `/api/v1/` with JWT/DRF or token auth + offline visit/order queue. |
| `P3-08` | **Customer/Vendor Portal & WhatsApp Automated Notifications** | B2B Distribution, Services | Medium | Auto-send WhatsApp PDF invoices/statements/payment reminders (huge demand in Egypt). |

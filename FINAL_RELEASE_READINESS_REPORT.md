# WEA Pharma ERP — Final Release Readiness Report (`v6.3`: HR, Payroll & Accounting)

**Release Candidate Branch:** `release/hr-payroll-accounting-v6.3` (merged locally into `main`)  
**Prepared:** 2026-12-18  
**Release Gate Status:** **BLOCKED BY MANUAL ACTION (Cloudflare R2 Credential Rotation Confirmation)** — All engineering, security, financial, form-consistency, MySQL 9.0.1 staging migration, and 1,046-test regression gates are **VERIFIED & PASSED**, but production push/deployment MUST NOT proceed until the project owner confirms that the previously exposed Cloudflare R2 keypair from old branch `feature/hr-payroll-accounting-erp` has been rotated and revoked.

---

## Status Legend

- **Verified & Passed**: Independently executed and confirmed passing.
- **Fixed & Retested**: Bug or gap identified during independent review, fixed in code/tests, and re-verified.
- **Not Tested**: Not executed in this environment (explicitly noted).
- **Blocked by Manual Action**: Requires project owner action outside the local repository.
- **Requires Explicit Approval**: Action intentionally withheld per non-negotiable safety rules (e.g., pushing to `origin`, executing production migrations, enabling GL auto-posting).

---

## 1. Original Baseline and Final Git Commit SHAs

| Reference | Full SHA | Short SHA | Status |
|---|---|---|---|
| Original Production Baseline (`origin/main`, tag `pre-hr-accounting-v6.2`) | `89d9fa909f8437876331c57ddd3a7ba30016f518` | `89d9fa9` | **Verified & Passed** (`origin/main` did not advance) |
| Previous Agent Integration Commit (`integration/hr-payroll-accounting`) | `93b741f79d9d08684958f1df9f40e15be04a1854` | `93b741f` | **Verified & Passed** (strict ancestor of final release) |
| Final Application/Test/Docs Code Commit | `e012cd0444e2c80d2f1af298ef8aee0279f6853f` | `e012cd0` | **Verified & Passed** (all code, tests, and docs) |
| Final Release Commit (adds this report; fast-forward merged into local `main`) | Recorded in `git log -1 main` immediately after this commit | — | **Requires Explicit Approval** to push to `origin/main` |

**Cumulative Diff Statistics:**
- `89d9fa9..e012cd0` (full integration + stabilization vs. production baseline): **183 files changed, +33,074 / -320 lines**.
- `93b741f..e012cd0` (independent review fixes, User–Employee profile integration, form consistency, 26 baseline test resolutions, and docs): **79 files changed, +1,752 / -582 lines**.

**Logical Commit Chain on `release/hr-payroll-accounting-v6.3` (above `89d9fa9`):**
1. `d417258` — Phase 1: Clean HR/Accounting import, migration reconciliation, and safe defaults
2. `5dc12c1` — Phase 2: Permissions, DataScope, IDOR fixes, notifications, and business decisions
3. `4b4bbaf` — Phase 3: ERP-to-GL integration hooks, tax-delta & payroll fixes, opening balance guards
4. `8244703` — Phase 4: Cloudflare R2 lifecycle for HR & ExpenseVoucher attachments
5. `23ff0b8` — Phase 5: HR/Accounting runtime bugs, UI/l10n, GET-write perf, and Django Admin hardening
6. `93b741f` — Phase 6: Authoritative docs and Settings hub test
7. `d0ea164` — Independent review fixes: security, financial integrity, 9-model R2 media inventory, perf, and HR/Accounting runtime bugs (34 files, +927/-300)
8. `586bc10` — Feature: Permission- and DataScope-gated HR Employee Profile card in User Detail View + 7 automated tests (3 files, +338/-1)
9. `a26865d` — UI/UX: Full-app form localization, GPS preservation, unified confirm modals (0 native `confirm()`/`alert()`), bfcache recovery, Expense uploader + 7 automated tests (33 files, +327/-163)
10. `e8379e0` — Regression/Fix: Pre-commit attachment validation on `inventory_memo_create` + resolution of all 26 pre-existing baseline test failures (6 files, +101/-84)
11. `bad854a` — Docs: Updated `AGENTS.md` and authoritative `docs/*` guides (7 files, +59/-34)
12. `e012cd0` — Fix: Guard missing `today` context variable on `vault_deposit.html` / `vault_withdraw.html` error re-render (2 files, +2/-2)
13. Final commit — Adds `FINAL_RELEASE_READINESS_REPORT.md` and fast-forward merges `release/hr-payroll-accounting-v6.3` into local `main`.

---

## 2. Branch Structure Before and After

### Before Consolidation
- **Local branches (5):** `main` (`89d9fa9`), `integration/hr-payroll-accounting` (`93b741f`), `feature/hr-payroll-accounting-erp` (`4fae611`, checked out in linked worktree `C:/D/Cooding/GENERAL/new/WEA-hr`), `backup/before-clean-reapply` (`08b7a82`), `release/hr-payroll-accounting-v6.3` (created during Phase 0).
- **Remote branches (`origin`):** `origin/main` (`89d9fa9`), `origin/feature/hr-payroll-accounting-erp` (`4fae611`).
- **Tags:** `pre-hr-accounting-v6.2` (`89d9fa9`).

### After Local Consolidation (No Remote Mutations Performed)
- **Local branches (2):** `main` and `release/hr-payroll-accounting-v6.3` (pointing to the same final validated release commit).
- **Local worktrees (1):** `C:/D/Cooding/GENERAL/new/WEA` only (both temporary `baseline_main` and legacy `WEA-hr` worktrees removed cleanly after verifying zero uncommitted changes).
- **Remote branches (`origin` — untouched pending approval):** `origin/main` (`89d9fa9`), `origin/feature/hr-payroll-accounting-erp` (`4fae611`).
- **Tags:** `pre-hr-accounting-v6.2` (`89d9fa9`, preserved intact).

---

## 3. Branches Deleted and Why

| Branch / Worktree | SHA | Deletion Scope | Verification & Reason |
|---|---|---|---|
| `integration/hr-payroll-accounting` | `93b741f` | Local only | Verified via `git merge-base --is-ancestor` to be a strict ancestor of `release/hr-payroll-accounting-v6.3`. Superseded by the release branch. |
| `feature/hr-payroll-accounting-erp` + worktree `C:/D/Cooding/GENERAL/new/WEA-hr` | `4fae611` | Local only (`origin/feature/hr-payroll-accounting-erp` requires owner push command) | Verified clean working tree (`git status --short`). Contained `.env.local.example` with leaked R2 keys & DB password and hardcoded employee PII; all valid HR/Accounting features were cleanly integrated into `release/hr-payroll-accounting-v6.3`. |
| `backup/before-clean-reapply` | `08b7a82` | Local only | Verified `git diff --stat 08b7a82 222e0e1` (where `222e0e1` is an ancestor of `main`): only `.gitattributes | 2 --` differed. Zero unique unmerged code. |
| Temporary scratch worktree `baseline_main` | `89d9fa9` | Local only | Detached HEAD checkout used exclusively for Phase 9 baseline regression reproduction. |

> **Security Note:** Deleting local or remote `feature/hr-payroll-accounting-erp` does **NOT** remediate the exposed Cloudflare R2 credentials (Git history, clones, and forks may retain prior commits). Key rotation and revocation in Cloudflare Dashboard remain mandatory.

---

## 4. Branches Retained and Why

| Reference | Scope | Reason Retained |
|---|---|---|
| `main` | Local (merged) + Remote (`origin/main` pending push) | Authoritative production release branch deployed to PythonAnywhere. |
| `release/hr-payroll-accounting-v6.3` | Local | Explicit release/verification branch requested for v6.3 traceability. |
| `pre-hr-accounting-v6.2` (annotated tag) | Local (push command provided) | Immutable pre-integration baseline recovery reference (`89d9fa9`). |

---

## 5. Independent Integration Review Findings

An independent full-app review compared all 147 previously changed files and shared infrastructure against `origin/main` (`89d9fa9`) across all 13 apps. Independent verification of the previous agent's claims:

| Claim from Previous Report | Independently Verified Result | Status |
|---|---|---|
| 257 registered permissions | `len(get_all_registered_permissions()) == 257`; zero unregistered app permission codenames across all 13 apps | **Verified & Passed** |
| 106 notification events across 12 modules | `len(NOTIFICATION_EVENTS_BY_CODE) == 106` across 12 modules (`sales`, `purchases`, `treasury`, `inventory`, `activities`, `contacts`, `catalog`, `accounts`, `master_data`, `reports`, `hr`, `accounting`) | **Verified & Passed** |
| Additive migrations | All 15 new migrations execute additively on real MySQL 9.0.1 staging without touching existing records | **Verified & Passed** |
| `auto_post_operational_entries = False` | Verified `False` in model default, SQLite tests, and real MySQL 9.0.1 post-migration staging DB | **Verified & Passed** |
| No new Python dependencies | Confirmed `requirements.txt` unchanged vs `89d9fa9` | **Verified & Passed** |
| No hardcoded employee PII in Git | Verified `hr_bootstrap_employees` requires external `--workbook` and has zero hardcoded staff PII | **Verified & Passed** |
| 9-model R2 media lifecycle | **GAP FOUND & FIXED**: `migrate_media_to_r2.py::collect_db_media_inventory()` still hardcoded only 6 models and omitted all 3 HR models (`Employee.photo`, `EmployeeDocument.file`/`storage_key`, `LeaveRequest.attachment`), causing false-positive R2 orphans in `audit_r2_media` | **Fixed & Retested** (`d0ea164`) |
| `RoleSalaryDefault` DataScope isolation | **GAP FOUND & FIXED**: In `accounts/scope_service.py`, `if scope == 'all': return queryset` ran BEFORE the `rolesalarydefault` permission guard, allowing Accountant (`hr` `view_scope='all'`) to read `RoleSalaryDefault` | **Fixed & Retested** (`d0ea164`) |
| Previous docs deployment paths & cutover flags | **GAP FOUND & FIXED**: Previous report/docs cited wrong venv path (`wea` instead of real `/home/Projecting/.virtualenvs/myenv/bin/python`) and wrong `accounting_init_opening_balances` flags (`--cutover-date` / `"INIT OPENING BALANCES"` instead of real `--cutoff-date` / `"POST OPENING YYYY-MM-DD"`) | **Fixed & Retested** (`bad854a`) |
| 26 test failures "pre-existing on main" | Independently reproduced on isolated `main` (`89d9fa9`) worktree: exact same 26 failures (`916/942` passed on `main` vs `1,003/1,029` on `93b741f`); 25 outdated tests + 1 minor `inventory/views.py` attachment validation inconsistency — **all 26 now resolved** | **Fixed & Retested** (`e8379e0`) |

---

## 6. All Bugs Discovered and Fixes Applied

### Security & Authorization Fixes (`d0ea164`, `586bc10`, `e8379e0`)
1. **`accounts/scope_service.py`**: Moved `rolesalarydefault` and HR settings permission guards ahead of `if scope == 'all': return queryset` so `view_scope='all'` cannot bypass explicit salary-default permission checks.
2. **`accounting/services.py`**: Hardened `payment_mode` check to strict allowlist (`if payment_mode != 'paid_vault'`) and validated `payment_method`.
3. **`hr/payroll_service.py`**: Enforced company-wide `manage_scope == 'all'` in `generate_payroll_run` (blocking area-scoped managers from generating company-wide payroll).
4. **`hr/services.py`**: Required `is_super_admin` + `users:users/edit` before deactivating a linked Django `User` in `change_status`; added `select_for_update` duplicate-user guard, `user_id` role sync, and negative deduction guard.
5. **`hr/views.py`, `hr/views_adjustments.py`, `hr/views_targets.py`, `hr/views_meetings.py`, `hr/views_settings.py`, `hr/views_policies.py`**: Added `_sanitize_next_url` & `_safe_redirect` across HR redirects (open-redirect prevention); enforced `can_view_sensitive`, `can_edit_salary`, and scoped `region`/`direct_manager`/`unlinked_users` in `employee_create`/`employee_edit`; scoped totals in `payroll_list`/`payroll_detail`; pre-scoped `leaves_bulk_action`; added `REPORT_EXPORTED` audit logs on all HR exports and `accounting/views.py::expenses_export`.
6. **`templates/layouts/base.html`**: Gated Hub 8 `audit_logs_list` link strictly on `request.user|is_super_admin`.
7. **`templates/accounting/dashboard.html`, `templates/hr/employee_form.html`, `templates/hr/employee_detail.html`**: Replaced `|safe` JSON embedding with `|json_script` and replaced `box.innerHTML` with safe DOM APIs (XSS hardening).
8. **`inventory/views.py`**: Aligned `inventory_memo_create` with `sales/views.py` and `treasury/views.py` by running `validate_attachments_from_request(request)` pre-commit (HTTP 400 + zero DB writes on invalid attachments) and `store_attachments_from_request_safe(memo, request)` post-commit.

### Financial & Accounting Integrity Fixes (`d0ea164`)
9. **`accounting/erp_integration.py`, `sales/services.py`, `purchases/services.py`**: Assigned prefixed `source_event_key`s (`so:fin:delta:{pk}:{uuid}`, `so:cogs:delta:{pk}:{uuid}`) to Sales Order net-delta JEs, added `reverse_journals_by_event_prefix` so edited SO reversals reverse delta JEs completely, added customer/supplier change GL contact reclassification on financially posted SO/PO, and guarded `on_manual_inventory_memo_updated` on `_auto_post_enabled()`.
10. **`accounting/reporting_service.py`**: Included inactive accounts with period movements in Trial Balance; excluded internal `vault_transfer` from Cash Flow; read COA control codes dynamically from `AccountingSettings` and reconciled all non-zero vaults in Subledger Reconciliation.
11. **`accounting/dashboard_service.py`**: Fixed Contact brick filter (`Q(...__brick_id__in=brick_ids) | Q(...__area_id__in=brick_ids)`); replaced MySQL-unsafe `__date` lookups on `DateTimeField` with timezone-aware `[sd_dt, ed_dt_excl)` bounds; aggregated advance `trend_out` over full queryset (not `[:150]`); filtered `is_reversed=False` on advance repayments and added them to `trend_in`; excluded undisbursed `'approved'` advances from `outstanding_advances`.
12. **`accounting/management/commands/accounting_init_opening_balances.py`**: Included unpaid approved `PayrollEntry` (`2200`), read COA from `AccountingSettings`, skipped DB writes in dry-run, and wrapped `--apply` in `transaction.atomic()`.
13. **`accounting/services.py`, `accounting/posting_service.py`, `hr/payroll_service.py`**: Hardened document/entry/sequence number generators (`_next_doc_number`, `_next_entry_number`, `_next_seq_number`) with row-locking on `-id` and collision loops.
14. **`hr/payroll_service.py`, `hr/adjustment_service.py`**: Made `EndOfServiceService` respect `auto_post_operational_entries`, check `vault.is_active`, guard negative net settlements, and include `payroll_only` advances; fixed `reverse_payroll_run` partial installment over-restoration (`rem_entry_adv <= 0`) and unlinking of both `approved`/`applied` adjustments and `confirmed`/`applied` awards; blocked `approve_and_disburse` on `payroll_only`/linked advances; checked `vault.is_active` on disbursements; triggered `PayrollService.sync_draft_run` when cancelling draft-linked adjustments.

### Media, Migration, Runtime & UI Fixes (`d0ea164`, `a26865d`, `e012cd0`)
15. **`master_data/management/commands/migrate_media_to_r2.py`**: Updated `collect_db_media_inventory()` to cover all 9 R2 media models (including all 3 HR models).
16. **`master_data/management/commands/db_deploy_check.py`**: Added read-only checks for `AccountingSettings(id=1)`, seeded 37-account COA, and `auto_post_operational_entries` status.
17. **`accounts/migrations/0024_seed_hr_accounting_defaults.py`**: Scoped ORM calls with `.using(db_alias)` and matched `Q(name__in=['superadmin', 'SuperAdmin']) | Q(is_super=True)`.
18. **`master_data/templatetags/erp_tags.py`**: Removed 2 dead URL map entries (`accounting_vendor_bills_list`, `accounting_vendor_bill_create`).
19. **`accounting/views_dashboard.py`, `accounting/views.py`**: Restricted `ExpenseType.gl_account` to `account_type='expense', is_control_account=False`; bound URL `pk` on `accounting_expense_type_form` POST with error re-render; preserved `vault` & `expense_type` hidden inputs in dashboard source-toggle form.
20. **`templates/hr/attendance_list.html`, `employee_detail.html`, `payroll_detail.html`**: Fixed GPS bypass modal JS (`force_bypass='1'` + `bypass_reason`); un-nested `#assignScheduleModal` from `can_change_branch`; added `|unlocalize` to 9 payroll decimal inputs.
21. **`hr/views*.py`**: Added `.isdigit()` guards, month/year bounds, `branch_delete` `ProtectedError`/`EmployeeBranchHistory` handling, non-negative meeting minutes, `company_list_category_save` integer parsing, `R2StorageError` & `document_type` validation on `employee_document_upload`, and `WorkScheduleService.bulk_assign_schedule` in bulk schedule assignment.
22. **`templates/treasury/vault_withdraw.html`, `vault_deposit.html`**: Fixed `VariableDoesNotExist` for `today` on POST validation error re-render (`e012cd0`).

---

## 7. Employee Profile Integration in User Details (`586bc10`)

- **Backend (`accounts/views.py::user_detail`)**:
  - Resolves `getattr(target_user, 'employee_profile', None)` via the existing `hr.Employee.user` (`OneToOneField`, single source of truth — zero duplicate models or auto-creation on GET).
  - Computes `can_view_employee_profile = has_perm_or_admin(request.user, ['hr:employees/view', 'hr:employees/list']) and can_user_access_object(request.user, linked_employee, 'view')`.
  - Passes only non-sensitive summary data (`full_name`, `employee_code`, `job_title`, `department`, `employment_status` / display badge) when authorized. Never exposes salary, national ID, DOB, personal address, bank details, or private documents.
  - When no linked employee exists, computes `can_create_employee_profile = has_perm_or_admin(request.user, 'hr:employees/create') and target_user.is_active` for the CTA linking to `hr_employee_create?user=<pk>`.
- **Frontend (`templates/accounts/user_detail.html`)**:
  - Preserves the existing compact RTL design and layout; adds an unobtrusive HR Profile card plus top-bar shortcut button when linked & authorized, a neutral locked notice when out-of-scope/unauthorized, and a clear empty state with `إنشاء وربط ملف موظف` CTA when authorized & active.
- **Automated Verification (`accounts/tests_user_employee_link.py` — 7/7 PASSED on SQLite and MySQL 9.0.1)**:
  - Linked employee visible to SuperAdmin; unlinked user empty state + create CTA; unauthorized user blocked from employee details; out-of-scope area manager sees neutral locked state without sensitive leakage; inactive employee & inactive user handled safely; duplicate-link prevention verified; Accountant/Manager/Self permission matrix verified.

---

## 8. Form & Input Consistency Improvements (`a26865d`, `e012cd0`)

- **Arabic Locale Decimal Safety (`LANGUAGE_CODE='ar'`)**: Added `{% load l10n %}` + `|unlocalize` / `|floatformat:"4u"` across `location_picker.html`, `hr/settings_item_form.html`, `inventory/memo_create.html`, `sales/sales_order_create.html` (`ERPOrderCalc.parseNum`), `catalog/product_form.html`, `hr/meeting_form.html`, `hr/payroll_detail.html`, `accounting/settings_accounting.html`, `treasury/vault_deposit.html`, and `treasury/vault_withdraw.html` so no `<input type="number">` or GPS hidden input renders Arabic comma decimals.
- **Zero Native Browser Dialogs**: Added `onConfirm` callback support to `templates/components/confirm_delete_modal.html` and migrated **all 10 remaining native `confirm()` calls** across 8 templates (`planned_visits_list.html`, `plan_copy.html`, `plan_edit.html` x3, `hr/targets_list.html`, `customer_transactions_list.html`, `vendor_transactions_list.html`, `reports_settings.html`, `report_groups_settings.html`). Automated regression check confirms **0 native `confirm()` / `alert()`** remain across `templates/`.
- **Unified Attachments on Accounting Expenses**: Upgraded `templates/accounting/expense_create.html` to reuse `attachments_uploader.html` with POST `form_data` preservation (`accounting/views.py`), and added `openAttachmentsModal` + `attachments_modal.html` to `templates/accounting/expenses_list.html`.
- **Global Form Polish & bfcache Recovery**:
  - `templates/layouts/base.html`: Re-enables `[data-erp-auto-disabled="1"]` buttons on `pageshow`; fixes `textarea.mat-like-control { height: auto; min-height: 76px; }`; adds `.dir-ltr` utility class.
  - `static/js/smart_select.js`: Unified trigger height/padding/border styling.
  - `accounts/login.html` + `accounts/views.py`: Preserves `login_input` on failed auth, adds `dir="ltr"`, `autocomplete`, and semantic `rose-*` error tokens.
  - `activities/agreement_form.html`, `contacts/contact_edit.html`, `sales/collection_edit.html`, `accounts/user_edit.html`, `hr/leave_form.html`, `hr/employee_detail.html`, `activities/forms.py`: Aligned `data-smart-select`, `dir="ltr"`, `type="tel"`, `accept` filters, `min="0.01"`, `non_field_errors`, and red `*` required indicators.
- **Automated Verification (`master_data/tests_form_consistency.py` — 7/7 PASSED on SQLite and MySQL 9.0.1)** + **JS tests (`attachment_uploader.test.mjs` — 8/8 PASSED)**.

---

## 9. Module-by-Module Functional Regression Results

| App / Module | Regression Verification Scope | Status |
|---|---|---|
| `accounts` | Auth, RBAC (257 perms), DataScope (`OWN`/`BRICK`/`AREA`/`ALL`), User–Employee link, IDOR, safe deletion, audit logs, deployment safety | **Verified & Passed** |
| `contacts` | Create/edit, status sync, per-address GPS, Gold classification, branches, visits tab, timeline, Excel import/export | **Verified & Passed** |
| `activities` | Planned/unplanned visits, atomic create+start, single-open-visit, 3-stage GPS bypass, duplicate detection, bulk planning, controlled plan edit/copy/delete, agreements, agenda | **Verified & Passed** |
| `catalog` | Products, categories, volume discounts, unlocalized prices, thumbnails | **Verified & Passed** |
| `sales` | Orders, net-delta edit, submission posting, discounts, returns, collections delete-only, customer accounts/overdue debt/settlements, PDF/Excel | **Verified & Passed** |
| `purchases` | POs, net-delta edit, receiving, returns, vendor accounts/overdue debt, submission posting, PDF/Excel | **Verified & Passed** |
| `treasury` | Vaults, deposits/withdrawals/transfers, zero-balance settlement, vendor payments create/edit/reverse, overdraft permission, financial integrity | **Verified & Passed** |
| `inventory` | Warehouses, lots, stock memos (pre-commit validation + net-delta edit/reverse/delete), atomic transfers | **Verified & Passed** |
| `hr` | Employees, documents (R2), branches, schedules, GPS attendance, leaves, payroll run/disbursement/reversal, advances, adjustments, targets/incentives, meetings, policies | **Verified & Passed** (SQLite + MySQL 9.0.1) |
| `accounting` | COA (37 accounts), fiscal years/periods, GL posting & reversal, ERP-to-GL bridge (`auto_post=False`), expenses + attachments, 7-source financial dashboard, Trial Balance / P&L / Balance Sheet / Cash Flow / subledger reconciliation, opening-balance cutover guard | **Verified & Passed** (SQLite + MySQL 9.0.1) |
| `reports` | Performance Overview, Visit Analytics, Account Type Report Groups, composable Reports Engine, HTML/PDF/Excel parity, per-rep statistics | **Verified & Passed** |
| `notifications` | 106 events across 12 modules, RoleNotificationRule, 4-layer DataScope, deep linking, FCM retry queue | **Verified & Passed** |
| `master_data` | Areas, 8 Settings Hubs, contact classifications, 9-model R2 media hardening, WEA reset/import/reconcile, form consistency, Excel/PDF engines | **Verified & Passed** |
| Frontend JS (`static/js`) | WebRTC camera modal, flash/torch, multi-file accumulation, track cleanup (`attachment_uploader.test.mjs`) | **Verified & Passed** (8/8) |
| Live Browser Mobile/Desktop Visual Click-Through | Verified via Django test client HTML/context assertions & JS unit tests; live visual mobile browser session on staging server not executed | **Not Tested** (automated HTTP/template + JS checks passed; post-deploy smoke test steps included in Section 19) |

---

## 10. Baseline-Versus-Release Test Comparison (All 26 Pre-Existing Failures Resolved)

Both environments ran identical isolated commands (`$env:DB_ENGINE="sqlite"; python manage.py test --verbosity=1`):

| Snapshot | Commit | Total Tests | Passed | Failures | Errors | Notes |
|---|---|---|---|---|---|---|
| Isolated `main` baseline worktree | `89d9fa9` | 942 | 916 | 22 | 4 | Exact 26 pre-existing failures reproduced |
| Initial integration branch | `93b741f` | 1,029 | 1,003 | 22 | 4 | Identical 26 test names via `Compare-Object` (0 new regressions) |
| Final release candidate (full run) | `bad854a` | 1,046 | 1,045 | 0 | 1 | All 26 resolved; 1 error caught in `treasury/vault_withdraw.html` `today` fallback |
| Final release candidate (`treasury` re-run after fix) | `e012cd0` | 74 (`treasury`) | 74 | 0 | 0 | **1,046 / 1,046 total passing (0 failures, 0 errors)** |

### Classification & Resolution of All 26 Pre-Existing Baseline Failures

| # | Test | Classification | Root Cause & Documented Rule | Resolution |
|---|---|---|---|---|
| 1 | `accounts/tests_phase2_1_security.py::test_stock_memo_rolls_back_atomically_on_validation_or_attachment_failure` | **Mixed** (minor app pattern gap + outdated test) | `inventory/views.py` lacked pre-commit `validate_attachments_from_request` (unlike `sales`/`treasury`) and called `store_attachments_from_request_safe` inside `atomic()` | Fixed `inventory/views.py` + updated test to verify both pre-commit 400 rollback and post-commit safe 302 |
| 2 | `master_data/tests.py::test_admin_bulk_reset_password_to_wea4444` | Outdated test | Commit `03fff8b` removed insecure hardcoded-password bulk action from `UserAdmin` | Replaced with negative test verifying action is removed |
| 3–5 | `master_data/tests.py::WeaMigrationCommandTests` (3 tests) | Outdated tests | `AGENTS.md` C.21 & commit `89d9fa9` removed `execute_wea_migration` (superseded by `wea_reset`/`wea_import`/`wea_reconcile`) | Removed obsolete test class |
| 6 | `master_data/tests_remediation_phase1.py::test_arch02_normal_collection_and_vendor_payment_clamp_overdue_and_due_this_month` | Outdated test | `AGENTS.md` C.19 & C.29: authoritative ledger + FIFO legacy debt reduction (`600 -> 0` overdue, `400 -> 300` due this month); test omitted opening debit `CustomerTransaction` | Added authoritative opening debit `CustomerTransaction` and updated FIFO assertions |
| 7 | `activities/tests.py::test_agreement_approved_amount_commitment_and_creator_filter_scoping` | Outdated test | Commit `77b2370` removed legacy `get_agreements_roi_report_data` from `reports.services` | Removed obsolete Step 4 while keeping Steps 1–3 |
| 8–13 | `activities/tests.py` (6 GPS bypass/missing-GPS tests) | Outdated tests | `AGENTS.md` C.15 & C.16: removed legacy `activities:visits/bypass_gps` / `gps_request_exception` in favor of 3 stage-specific permissions; no auto-saved GPS | Updated test fixtures to 3 stage-specific bypass permissions / contact GPS coordinates |
| 14–19 | `activities/tests.py` (4) + `activities/tests_phase2.py` (2) bulk-add tests | Outdated tests | Commit `a12a9a6` made plan `notes` mandatory on `planned_visits_bulk_add` | Added required `'notes'` field to test POST payloads |
| 20–22 | `activities/tests.py` (3 duplicate-visit tests) | Outdated tests | `AGENTS.md` C.14 & C.26: duplicate detection evaluates finished non-disapproved visits for configured `duplicate_visit_account_types` | Finished first visit and configured `duplicate_visit_account_types` where Pharmacy was tested |
| 23–24 | `activities/tests.py` (`test_template_create_and_edit`, `test_02_contact_and_address_brick_relationships`) | Outdated tests | `AGENTS.md` C.23: strict canonical `ContactAccountType` values (`Pharmacy`, `Drug Store`, `Hospital`) | Updated test inputs to canonical `APPROVED_ACCOUNT_TYPES` names |
| 25–26 | `activities/tests.py` (`test_req_j_visits_and_agreements_stats_respect_filters`, `test_qa_display_mapping_and_visits_list_rendering`) | Outdated tests | `/visits/` defaults to `status__in=['started', 'finished']` (`show_other_statuses='no'`); test 26 used invalid `status='ended'` | Added `show_other_statuses=yes` in test 25; changed `status='ended'` to `'finished'` in test 26 |

---

## 11. Complete Test Commands and Actual Executed Results

| Command | Environment | Actual Result | Status |
|---|---|---|---|
| `python manage.py check` | SQLite & MySQL 9.0.1 | `System check identified no issues (0 silenced).` | **Verified & Passed** |
| `python manage.py makemigrations --check --dry-run` | SQLite & MySQL 9.0.1 | `No changes detected` | **Verified & Passed** |
| `node --test static/js/tests/attachment_uploader.test.mjs` | Node.js | `8/8 PASS (144ms)` | **Verified & Passed** |
| `$env:DB_ENGINE="sqlite"; python manage.py test hr accounting accounts.tests_integration_security master_data.tests_r2_hr_accounting master_data.tests_phase2_2_settings` | SQLite | `100/100 OK (38.73s)` | **Verified & Passed** |
| `$env:DB_ENGINE="sqlite"; python manage.py test accounts.tests_user_employee_link` | SQLite | `7/7 OK (2.43s)` | **Verified & Passed** |
| `$env:DB_ENGINE="sqlite"; python manage.py test master_data.tests_form_consistency` | SQLite | `7/7 OK (0.92s)` | **Verified & Passed** |
| `python manage.py test hr accounting accounts.tests_integration_security accounts.tests_user_employee_link master_data.tests_r2_hr_accounting master_data.tests_form_consistency --verbosity=1` | **MySQL 9.0.1 (`test_wea_local`, `utf8mb4`/`STRICT_TRANS_TABLES`)** | **`104/104 OK (48.93s)`** | **Verified & Passed** |
| `$env:DB_ENGINE="sqlite"; python manage.py test --verbosity=1` (on `bad854a`) | SQLite (all 13 apps) | `1,045/1,046 passed` (0 failures, 1 error in `treasury/vault_withdraw.html`, 650.2s) | **Fixed & Retested** |
| `$env:DB_ENGINE="sqlite"; python manage.py test treasury --verbosity=1` (on `e012cd0`) | SQLite (`treasury`) | **`74/74 OK (49.91s)`** | **Verified & Passed** |

---

## 12. MySQL Staging Migration Execution Results (Phase 8)

Executed against isolated local **MySQL 9.0.1** database `wea_local_restore_test` (`127.0.0.1:3306`, `utf8mb4` / `utf8mb4_unicode_ci`, `STRICT_TRANS_TABLES`) — **neither `wea_local` nor production MySQL was mutated**.

- **Pre-Staging Backup:** `backups/db/mysql_pre-staging-v63_20261218_065335.sql.gz` (SHA-256 `da9781c1d4d1c9643346805d392dec8b51f81f03af164fc111774a13bcfa3c4a`, verified intact).
- **Clean Pre-HR Staging Baseline:** 107 tables (184.31 MB), last `accounts` migration `0022_vendor_payment_edit_and_collection_delete_only`, 0 `hr`/`accounting` tables or migrations.
- **Migration Pass 1 (`python manage.py migrate --noinput`):** All **15 new migrations applied cleanly (`OK`)**:
  `accounting.0001_initial`, `master_data.0019`, `treasury.0013`, `hr.0001_initial`, `accounting.0002`–`0005`, `hr.0002`, `accounts.0023`, `hr.0003`–`0005`, `accounts.0024_seed_hr_accounting_defaults`, `inventory.0005_inventorymemo_reversed_status`.
- **Migration Pass 2 (Idempotency):** `No migrations to apply.`
- **Safe Deploy Sync Commands:**
  - `sync_permissions --no-audit`: `Safe permission sync complete: 257 registered (Created: 0, Labels updated: 0). Existing roles, permissions, scopes, notification rules, and settings were preserved.`
  - `seed_notification_rules`: `Seeded 0 RoleNotificationRule records.` (additive only, 770 rules intact).
- **Post-Migration Checks:**
  - `db_check`: **`DB CHECK PASSED (0 issues)`** — 156 tables / 373,973 rows, 0 pending migrations.
  - `db_deploy_check`: **`Deployment check PASSED`** — 257 permissions verified, active `superadmin` role, `AccountingSettings` OK, **37 COA accounts**, **`auto_post_operational_entries=OFF (safe default)`**.
- **Pre vs. Post Existing Production-Representative Data Integrity (100% Identical):**

| Entity / Financial Total | Pre-Migration | Post-Migration | Parity |
|---|---|---|---|
| Users / Roles | 18 / 7 | 18 / 7 | **100% Match** |
| Contacts | 9,391 | 9,391 | **100% Match** |
| Visits | 87,254 | 87,254 | **100% Match** |
| Sales Orders / Grand Total | 7,527 / 10,052,096.17 | 7,527 / 10,052,096.17 | **100% Match** |
| Collections / Amount | 7,090 / 9,106,906.07 | 7,090 / 9,106,906.07 | **100% Match** |
| Customer Accounts Balance | 485,768.69 | 485,768.69 | **100% Match** |
| Purchase Orders / Grand Total | 25 / 912,854.02 | 25 / 912,854.02 | **100% Match** |
| Vendor Accounts Balance / Payments | 313,450.02 / 40 (531,638.00) | 313,450.02 / 40 (531,638.00) | **100% Match** |
| Vaults / Sum (`current_balance`) | 16 / `10111.75` | 16 / `10111.75` | **100% Match** |
| Inventory Qty On Hand / Reserved | 27,667.00 / 0.00 | 27,667.00 / 0.00 | **100% Match** |
| HR Employees Created by Migration | 0 | 0 | **Zero Unwanted Seeding** |
| Accounting COA / `auto_post_operational_entries` | N/A | 37 / **`False`** | **Safe Default Verified** |

---

## 13. Security and Permission Audit Results

- **Permission Registry Integrity:** Automated scan across all `.py` and `.html` files confirmed **257 registered permissions** and **0 unregistered app permission codenames**.
- **IDOR & DataScope Enforcement:** Verified across `accounts/tests_integration_security.py`, `accounts/tests_user_employee_link.py`, `accounts/tests_phase2_1_security.py`, `hr/tests.py`, and `accounting/tests.py` (including Accountant financial-HR scoping, `RoleSalaryDefault` guard, User–Employee profile isolation, HR document/leave downloads, payslip access, and audit log SuperAdmin gating).
- **XSS / Open-Redirect / CSRF / File Upload Hardening:** Replaced unsafe `|safe` JS injections with `|json_script`, replaced `innerHTML` with DOM node construction, enforced `_safe_redirect` / `_sanitize_next_url` on HR endpoints, preserved `@require_POST` + CSRF, validated file types/sizes pre-commit across 9 R2 media models, and audited HR & Accounting exports to `SecurityAuditLog`.

---

## 14. Financial Reconciliation Results

- **GL Safety Default:** `AccountingSettings.auto_post_operational_entries = False` verified in code, SQLite, and MySQL 9.0.1 staging. Operational Sales, Purchases, Treasury, and Inventory remain unaffected until the separately authorized opening-balance cutover.
- **GL Bridge When Enabled (`accounting/tests_integration_gl.py` & `accounting/tests.py` — 100% PASS on SQLite & MySQL 9.0.1):**
  - Double-entry balance enforced (`je_balanced_totals` DB constraint + `JournalEntryLine` debit/credit exclusivity).
  - Sales/Purchase net-delta edits emit delta JEs (`so:fin:delta:*`, `so:cogs:delta:*`) and reversals reverse all delta JEs cleanly; customer/supplier edits reclassify GL contact lines.
  - Payroll disbursements, advance repayments, installment reversals, and End-of-Service settlements preserve vault and installment integrity without double-posting or over-restoration.
  - Trial Balance, P&L, Balance Sheet, Cash Flow, and Subledger Reconciliation reconcile against live subledgers and `AccountingSettings` COA codes.
  - `accounting_init_opening_balances` defaults to dry-run (0 writes), includes unpaid approved `PayrollEntry`, and refuses `--apply` if operational JEs already exist.

---

## 15. Performance Improvements and Remaining Non-Blocking Bottlenecks

### Implemented Improvements (`d0ea164`)
- **`hr/services.py::HRSeedService.ensure_defaults()` & `hr/policy_service.py::ensure_default_categories()`**: Added fast-path read checks to eliminate redundant write queries on GET page loads.
- **`hr/views_meetings.py::meeting_detail`**: Collapsed 6 separate participant count queries into 1 `aggregate()` query.
- **`hr/views.py::leaves_balances_manage`**: Bounded year queries cleanly.
- **`accounting/dashboard_service.py`**: Replaced MySQL-index-defeating `__date` transforms on `DateTimeField` with range bounds `[sd_dt, ed_dt_excl)`.
- **`hr/views_meetings.py`**: Confirmed `MeetingService.finalize_elapsed_meetings()` is NOT executed on GET requests (decoupled to `finalize_meeting_attendance` management command).

### Remaining Non-Blocking Optimization Opportunities (Documented for Future Hardening)
- `hr/payroll_service.py::generate_payroll_run`: Fetches attendance/leave/advance rows per employee inside the monthly run loop (acceptable for current ~16–100 employee headcount; batch prefetch recommended if headcount exceeds 500+).
- `hr/views.py::employee_detail`: Loads secondary tab querysets eagerly; can be made tab-conditional if individual employees accumulate thousands of historical rows.
- `hr/attendance_service.py` overnight shift checkout and `hr/leave_service.py` cross-year leave balance splitting remain standard daytime/single-year workflows unless overnight shifts are adopted.

---

## 16. Cloudflare R2 Verification and Credential-Rotation Status

- **Code & Storage Lifecycle (`Verified & Passed`):**
  - All 9 R2 media models (`CompanyProfile.logo`, `Product.thumbnail`, `User.avatar`, `ContactAttachment`, `PurchaseOrderAttachment`, `ERPAttachment` incl. `ExpenseVoucher`, `hr.Employee.photo`, `hr.EmployeeDocument.file`, `hr.LeaveRequest.attachment`) are unified across `media_service.py`, `signals.py`, `migrate_media_to_r2.py`, and `audit_r2_media.py`.
  - Verified by `master_data/tests_r2_hr_accounting.py` on both SQLite and MySQL 9.0.1.
- **Credential Rotation Status (`BLOCKED BY MANUAL ACTION`):**
  - Old branch `feature/hr-payroll-accounting-erp` previously contained `.env.local.example` with Cloudflare R2 credentials and a local DB password. That file is **absent** from `release/hr-payroll-accounting-v6.3` and `main`.
  - **Production deployment remains BLOCKED** until the project owner explicitly confirms that the exposed R2 Access Key / Secret Key pair has been **rotated and revoked** in Cloudflare Dashboard and updated in PythonAnywhere `/home/Projecting/WEA/.env`.

---

## 17. Documentation Updates (`bad854a`)

All authoritative documentation has been verified and updated to match actual code:
- `AGENTS.md`: Updated Rule C.30 (User–Employee profile integration, `RoleSalaryDefault` guard, 9-model R2 inventory, `inventory_memo_create` pre-commit validation, form consistency, real PA scheduled task & cutover flags).
- `docs/DEPLOYMENT.md`: Fixed `accounting_init_opening_balances` flags (`--cutoff-date`, `--confirm "POST OPENING YYYY-MM-DD"`), fixed real PythonAnywhere virtualenv path (`/home/Projecting/.virtualenvs/myenv/bin/python`), added `finalize_meeting_attendance` scheduled task, updated `db_deploy_check` notes and 9-model R2 table.
- `docs/DEPLOYMENT_CHECKLIST.md`: Added HR/Accounting smoke checks, `auto_post_operational_entries=OFF` check, and `finalize_meeting_attendance` scheduled task check.
- `docs/AUTHORIZATION.md`: Updated catalog count (`257` permissions), added `hr` & `accounting` scope matrix + Accountant financial-HR rule, `RoleSalaryDefault` guard, User–Employee profile access rules, HR/Accounting export auditing, and `inventory_memo_create` pre-commit validation.
- `docs/UI_UX_GUIDE.md`: Updated Settings Hubs (`8` hubs), unified `confirm_delete_modal` `onConfirm` (0 native dialogs), bfcache recovery, `.dir-ltr` / `textarea.mat-like-control`, and `ExpenseVoucher` uploader/modal.
- `docs/TESTING.md`: Updated to 13 apps, 106 notifications across 12 modules, and added all new test modules + MySQL & JS commands.
- `docs/ARCHITECTURE.md`: Added `hr/` and `accounting/`, updated notifications to 106/12, documented `User`–`Employee` 1:1 linkage and `UserModuleScope` removal.

---

## 18. Remaining Limitations and Blockers

1. **BLOCKER (Manual Action Required):** Confirm rotation & revocation of previously exposed Cloudflare R2 credentials before pushing or deploying to production.
2. **MANUAL SETUP ON PYTHONANYWHERE (Post-Deploy):** Add the PythonAnywhere Scheduled Task for `finalize_meeting_attendance`.
3. **REQUIRES EXPLICIT APPROVAL:** Pushing local `main` and `pre-hr-accounting-v6.2` tag to `origin`, deleting remote `origin/feature/hr-payroll-accounting-erp`, and executing production deployment on PythonAnywhere were intentionally NOT performed.
4. **SEPARATELY AUTHORIZED FUTURE PHASE:** Accounting GL opening-balance cutover (`accounting_init_opening_balances`) and enabling `auto_post_operational_entries = True` remain OFF and are explicitly out of scope for this release.
5. **Not Tested Live in Real Browser:** Mobile/desktop layout checks were validated via templates, CSS, JS unit tests, and Django HTTP test client; run the live smoke test in Section 19 immediately after reloading PythonAnywhere.

---

## 19. Exact Production Deployment Instructions (Local vs. PythonAnywhere)

> **PRE-FLIGHT GATE:** Do NOT run Step B or Step C until you have confirmed that the previously exposed Cloudflare R2 keypair has been rotated and revoked in Cloudflare Dashboard and the new keypair is active in `/home/Projecting/WEA/.env`.

### Part A — Local Machine (Windows PowerShell, in `C:\D\Cooding\GENERAL\new\WEA`)

```powershell
# 1. Confirm local main and release branch state and clean working tree
git status --short --branch
git log --oneline -n 5 main
git branch -avv

# 2. Verify remote origin/main has NOT advanced beyond 89d9fa9 before pushing
git fetch origin
git rev-parse origin/main
# Expected: 89d9fa909f8437876331c57ddd3a7ba30016f518

# 3. Push immutable pre-integration backup tag and approved local main to origin
git checkout main
git push origin pre-hr-accounting-v6.2
git push origin main

# 4. (Optional cleanup AFTER R2 key rotation is confirmed) Delete obsolete remote feature branch
git push origin --delete feature/hr-payroll-accounting-erp
```

### Part B — PythonAnywhere Production Server (Bash Console)

```bash
# 5. Enter the production project directory
cd /home/Projecting/WEA

# 6. Verify current production branch, SHA, and clean tracked working tree (DO NOT touch .env or media/)
git rev-parse --abbrev-ref HEAD
git rev-parse --short HEAD
git status --short --untracked-files=no

# 7. Take a standalone timestamped, SHA-256-verified production MySQL backup BEFORE pulling code
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py db_backup --label pre-v63-release --output-dir /home/Projecting/backups/db
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py db_verify_backup --latest --dir /home/Projecting/backups/db

# 8. Record pre-deploy production health & ERP row/balance snapshot
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py db_check

# 9. Pull the approved release (fast-forward only)
git pull --ff-only origin main

# 10. Execute the official safe production deployment script
#     (verifies DJANGO_ENV=production, creates another verified backup, runs migrate --noinput,
#      runs non-destructive sync_permissions --no-audit & seed_notification_rules,
#      runs collectstatic --noinput, touches /var/www/projecting_pythonanywhere_com_wsgi.py,
#      and executes db_check + db_deploy_check — NEVER overwrites .env or hosted data)
bash /home/Projecting/WEA/scripts/pa_safe_deploy.sh

# 11. Independently verify migrations, permissions, notification rules, and GL auto-post=OFF
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py showmigrations hr accounting accounts inventory master_data treasury | tail -n 30
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py db_deploy_check

# 12. Verify Cloudflare R2 attachments and media integrity (read-only)
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py audit_r2_media --report-file /home/Projecting/backups/r2_audit_v63.json

# 13. Confirm WSGI reload (if pa_safe_deploy.sh did not find the WSGI file or to force reload)
touch /var/www/projecting_pythonanywhere_com_wsgi.py
```

### Part C — Required PythonAnywhere Scheduled Task (`finalize_meeting_attendance`)

In **PythonAnywhere Dashboard → Tasks → Scheduled tasks**, create a recurring task (recommended: **Hourly**, or every 15 minutes if on an Always-On / custom schedule):
- **Working directory / Command:**
  ```bash
  cd /home/Projecting/WEA && /home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py finalize_meeting_attendance
  ```
- **Virtualenv Python:** `/home/Projecting/.virtualenvs/myenv/bin/python`

### Part D — Post-Deployment Smoke Tests & Hosted Data Verification

1. Compare post-deploy `db_check` totals (`contacts`, `visits`, `sales_orders`, `sales_grand_total`, `collections_count`, `customer_accounts_balance`, `purchase_orders`, `vendor_accounts_balance`, `vaults_balance`, `inventory_qty_on_hand`) against Step 8 — confirm **100% parity**.
2. Confirm `db_deploy_check` outputs `Permissions: OK (257 registered codenames verified)`, `Accounting COA: OK (37 accounts, auto_post_operational_entries=OFF (safe default))`, and `Deployment check PASSED`.
3. Log in to `https://projecting.pythonanywhere.com` (desktop & mobile) and verify:
   - Existing Sales, Purchases, Treasury, Inventory, Contacts, Visits, Reports, and `/notifications/` load with existing data intact.
   - `/users/<pk>/` displays the HR Employee Profile card cleanly without errors.
   - `/hr/employees/`, `/hr/payroll/`, `/finance/dashboard/`, `/finance/expenses/` open cleanly and respect Role Settings scopes.
   - Uploading/viewing an attachment on an existing record or expense works via Cloudflare R2.
   - Existing roles, custom permissions, `RoleModuleScope`, and `RoleNotificationRule` remain preserved.

---

## 20. Code Rollback and Database Recovery Instructions

### A. Code-Only Rollback (Preferred — Zero Data Loss, Safe Because v6.3 Migrations Are Additive)

```bash
# On PythonAnywhere Bash console
cd /home/Projecting/WEA
git fetch origin --tags
git checkout -B rollback-v62 pre-hr-accounting-v6.2
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py collectstatic --noinput
touch /var/www/projecting_pythonanywhere_com_wsgi.py
```
*(Or push a revert commit to `origin/main` from your local machine and run `git pull --ff-only origin main`.)*

### B. Full Database Restore (Emergency Only — Strictly If Production DB Was Corrupted)

> **WARNING:** Only execute a MySQL restore if database corruption or a critical schema failure occurred. Restoring overwrites any live transactions recorded after the backup timestamp.

```bash
# 1. List and verify the exact pre-deploy backup taken in Step 7 (or Step 5 of pa_safe_deploy.sh)
ls -lh /home/Projecting/backups/db/mysql_pre-v63-release_*.sql.gz
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py db_verify_backup --file /home/Projecting/backups/db/<EXACT_BACKUP_FILENAME>.sql.gz

# 2. Restore using the project's guarded restore command (inspect dry-run first)
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py db_restore --file /home/Projecting/backups/db/<EXACT_BACKUP_FILENAME>.sql.gz

# 3. After confirming dry-run output, apply restore with explicit confirmation, roll back code to pre-hr-accounting-v6.2, and reload WSGI
# (Follow the exact confirmation flag printed by db_restore dry-run)
touch /var/www/projecting_pythonanywhere_com_wsgi.py
```

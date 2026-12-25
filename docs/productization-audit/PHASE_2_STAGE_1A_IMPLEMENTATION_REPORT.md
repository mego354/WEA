# Phase 2 — Stage 1A Implementation Report: Baseline Stabilization & Test Regression Fixes

> **Stage:** Stage 1A — Baseline Green
> **Date:** 2026-12-25
> **Status:** **COMPLETE** (1,225 / 1,225 Django tests PASS, 15 / 15 Node.js JS tests PASS, 0 failures, 0 errors)
> **Database Safety:** All checks and tests ran strictly on isolated in-memory SQLite (`DB_ENGINE=sqlite`, `SQLITE_DB_PATH=:memory:`, `ALLOW_LOCAL_MEDIA_DEV=1`). Zero production or `wea_local` records were accessed or modified.

---

## 1. Implementation Summary

Stage 1A resolved all **18 baseline test regressions** (14 errors + 4 failures) through **3 real application fixes** and **3 stale test corrections**, with **zero new migrations** and zero unintended changes to business logic, financial posting, permissions enforcement, DataScope, or production configuration.

| # | Area | Baseline State | Classification | Fix Applied |
|---|---|---|---|---|
| 1 | 13 `treasury.tests.VaultBalanceExceedingPaymentTestCase.*` errors (`MultipleObjectsReturned`) | 13 Errors | **Real Migration Seeding Bug + Non-Specific Test Lookup** | Updated `accounts/migrations/0025`, `0026`, `0027` to use lookup-first (`Permission.objects.filter(codename=...).order_by('id').first()`, matching `0028`) so fresh DBs/test runs never duplicate the 8 ERP namespaced codenames across `ContentType`s; updated `treasury/tests.py:1027` to call canonical `sync_registered_permissions()`. |
| 2 | `reports.tests.test_visit_analytics_phase2...test_security_tampered_and_malformed_query_params` (`TemplateSyntaxError` on `GET /home/settings/report-groups/`) | 1 Error | **Real Production Template Bug (HTTP 500)** | Joined 5 split multi-line Django template tags (`{{ g.display_order }}`, `{{ at }}`, `{% else %}`, `{% endif %}`) onto single lines in `templates/settings/report_groups_settings.html:49-50, 71-72, 112-113, 167-170`. |
| 3 | `hr.tests_improvements...test_employees_list_defaults_to_active_and_respects_all_and_specific_status` (`/hr/employees/?status=all` returning `'active'`) | 1 Failure | **Real Application Filter Bug** | Updated `hr/views.py:107` (`_resolve_employee_status_filter`) to call `parse_multi_str(request.GET, 'status', exclude_values=('',))` so explicit `?status=all` is preserved while omitting `status` still defaults to `['active']`. |
| 4 | `activities.tests.VisitsScopeGbsTests.test_02_contact_and_address_brick_relationships` | 1 Failure | **Stale Test** | Replaced retired `'customer_category': 'A'` with valid current `'HL'` (`contacts/constants.py:10-14`, `contacts.0016`) at `activities/tests.py:5128`. |
| 5 | `master_data.tests_contact_classifications...test_contact_create_edit_and_admin_enforce_validation` | 1 Failure | **Stale Test** | Replaced retired `'customer_category': 'A'` with `'HL'` at `master_data/tests_contact_classifications.py:224, 238, 262`. |
| 6 | `activities.tests_plan_editing_and_copy...test_multiselect_and_smart_search_filters_on_edit_and_copy_pages` | 1 Failure | **Stale Test** | Updated `activities/tests_plan_editing_and_copy.py:795` to assert `'choice_multiselect.js'` and `'data-alias-account-type="1"'` instead of retired `'account_type_multiselect.js'`. |

---

## 2. Permission Safety Analysis (Task 1)

- **Root Cause Verified:** All 269 ERP permissions in `accounts/permission_registry.py` use globally unique namespaced codenames (`<module>:<resource>/<action>` or `module:<module>`), distinct from Django's built-in `add_*/change_*/delete_*/view_*` per-model permissions.
- **Why Duplicates Occurred on Fresh DBs / Tests:**
  - `accounts/migrations/0005` & `0011` invoke `sync_registered_permissions()` (`accounts/management/commands/sync_permissions.py:22-63`), which creates all 269 catalog permissions under their respective module `ContentType` (`hr.employee`, `contacts.contact`, `accounting.account`, etc.).
  - Subsequently, `accounts/migrations/0025`, `0026`, and `0027` called `Permission.objects.update_or_create(codename=..., content_type=role_ct, ...)`, inserting a second unintended row under `ContentType(accounts, role)` for **8 namespaced ERP codenames** (`hr:employees/delete`, `contacts:contacts/add_address`, `accounting:expenses/edit`, `accounting:expenses/delete`, `hr:attendance/view_gps_details`, `hr:attendance/delete`, `hr:attendance/run_absence_detection`, `hr:leaves/export`).
  - `accounts/migrations/0028` had already adopted the safe lookup-first pattern (`Permission.objects.filter(codename=codename).order_by('id').first()`).
  - Simultaneously, `treasury/tests.py:1037-1042` looped over all 269 registered permissions calling an unqualified `Permission.objects.get_or_create(codename=p['codename'], defaults={'content_type': vault_ct})`, triggering `MultipleObjectsReturned`.
- **Why No New Migration (`0029`) Was Added:** On existing live WEA installations, `0005` and `0011` ran historically before those 8 codenames existed in the catalog, so `0025`–`0027` inserted them once without creating duplicates. Fixing `0025`–`0027` to match `0028` prevents duplicates on all fresh DBs/test runs, and updating `treasury/tests.py` to use `sync_registered_permissions()` guarantees canonical `ContentType` lookups while preserving 100% of existing production permissions, role assignments, user assignments, and DataScope behavior.

---

## 3. Files Modified & Added

### Modified Files (9)
1. `accounts/migrations/0025_seed_hr_employee_delete_permission.py` — lookup-first permission resolution matching `0028`.
2. `accounts/migrations/0026_add_address_and_expense_crud_permissions.py` — lookup-first permission resolution matching `0028`.
3. `accounts/migrations/0027_seed_hr_attendance_leave_granular_permissions.py` — lookup-first permission resolution matching `0028`.
4. `treasury/tests.py` — replaced unqualified `Permission.objects.get_or_create(codename=...)` loop with `sync_registered_permissions()`.
5. `templates/settings/report_groups_settings.html` — joined 5 split Django template tags onto single lines (zero functional/UI changes).
6. `hr/views.py` — passed `exclude_values=('',)` to `parse_multi_str(request.GET, 'status', ...)` inside `_resolve_employee_status_filter`.
7. `activities/tests.py` — updated stale `'customer_category': 'A'` -> `'HL'`.
8. `master_data/tests_contact_classifications.py` — updated 3 stale `'customer_category': 'A'` -> `'HL'`.
9. `activities/tests_plan_editing_and_copy.py` — updated stale `'account_type_multiselect.js'` assertion -> `'choice_multiselect.js'` + `'data-alias-account-type="1"'`.

### Added Files (1)
- `docs/productization-audit/PHASE_2_STAGE_1A_IMPLEMENTATION_REPORT.md` (this report).

### Migrations Added
- **None (0 new migrations).** `python manage.py makemigrations --check --dry-run` reports `No changes detected`.

---

## 4. Empirical Verification Results

| Check / Suite | Environment | Result | Details |
|---|---|---|---|
| **Baseline Focused Capture (Pre-Fix)** | In-memory SQLite | `FAILED (failures=4, errors=14)` | 18/18 regressions reproduced in 5.067s |
| **Focused Regression Suite (Post-Fix)** | In-memory SQLite | **PASS (`OK`)** | `Ran 18 tests in 20.325s` (0 failures, 0 errors) |
| **Django System Check** | In-memory SQLite | **PASS** | `System check identified no issues (0 silenced).` |
| **Migration Consistency Check** | In-memory SQLite | **PASS** | `No changes detected` |
| **Full Node.js JS Test Suite** | Node `node:test` | **PASS** | `15 / 15 passed` (0 failed, 142.7ms) |
| **Full Django Automated Suite** | In-memory SQLite | **PASS (`OK`)** | **`Ran 1225 tests in 715.463s` (0 failures, 0 errors)** |

---

## 5. Compatibility & Regression Assessment
- **Existing WEA Installations:** 100% compatible. Migrations `0025`–`0027` are already recorded as applied on existing DBs; `templates/settings/report_groups_settings.html` fixes a real HTTP 500 bug on `/home/settings/report-groups/`; `hr/views.py:107` restores `/hr/employees/?status=all` without altering the shared `parse_multi_str` default for any other app.
- **Unaffected Domains:** Zero edits to `sales`, `purchases`, `inventory`, `treasury/services.py`, `accounting`, `notifications`, `accounts/permissions.py`, `accounts/scope_service.py`, `hr/payroll_service.py`, or `config/settings.py`.
- **Documentation / `AGENTS.md`:** No behavioral contract in `AGENTS.md` changed (all fixes restored already-documented behavior), so `AGENTS.md` required no edits in Stage 1A.

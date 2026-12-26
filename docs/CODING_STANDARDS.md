# Coding Standards & Guidelines

This document establishes the mandatory software engineering standards, patterns, and security practices for Commercial ERP/CRM.

---

## 1. Architectural Patterns & Layering

```text
[ View Layer ] (app/views.py)
  - Handle HTTP requests, parsing GET/POST parameters
  - Enforce permissions (@require_permission)
  - Scope querysets (get_scoped_queryset)
  - Delegate mutations to Service Layer
  - Return HTTP response / JSON / Render template

[ Service Layer ] (app/services.py)
  - Encapsulate business invariants & domain logic
  - Multi-table writes wrapped in @transaction.atomic
  - Concurrency locking with select_for_update()
  - Emit SecurityAuditLog and ApprovalAuditLog records

[ Persistence Layer ] (app/models.py)
  - Database schema definitions, ForeignKeys, indexes
  - Model properties, string representations (__str__)
  - Zero cross-app business mutations in save() methods
```

---

## 2. Security & Data Isolation Standards

1. **Insecure Direct Object Reference (IDOR) Prevention**:
   - Never query models by `pk` globally without scoping:
     ```python
     # INCORRECT (Vulnerable to IDOR)
     order = get_object_or_404(SalesOrder, pk=pk)

     # CORRECT (Strictly Scoped)
     scoped_orders = get_scoped_queryset(SalesOrder.objects.all(), request.user, 'salesorder')
     order = get_object_or_404(scoped_orders, pk=pk)
     ```
2. **Access Control**:
   - Every view must enforce action permissions via `@require_permission('module:entity/action')`.
   - Every mutation must verify object authorization with `can_user_access_object(request.user, obj, action)`.
3. **Permission-Driven Approval (No Anti-Self-Approval)**:
   - Anti-self-approval has been removed across all models. Any user holding the required `*:approve` permission within their authorized `ScopeResolutionService` data scope may approve records (including their own), while users lacking `*:approve` remain strictly blocked in `can_user_access_object(..., 'approve')` and domain services.
4. **Input Validation**:
   - Always validate numbers (e.g. positive quantities, 0-100% discount limits, non-negative shipping).
   - Never trust frontend role or scope parameters.

---

## 3. Database & Concurrency Guidelines

1. **Atomic Transactions**:
   - All state transitions and multi-record writes must be decorated with `@transaction.atomic`.
2. **Row Locking (`select_for_update`)**:
   - Financial ledger postings, cash vault debits/credits, and inventory stock deductions must acquire row-level locks using `select_for_update()` to prevent race conditions:
     ```python
     stock = InventoryStock.objects.select_for_update().get(warehouse=wh, product=prod)
     ```
3. **N+1 Query Prevention**:
   - Every list view must optimize querysets using `select_related` for ForeignKeys and `prefetch_related` for ManyToMany relationships:
     ```python
     queryset = queryset.select_related('customer', 'source_warehouse', 'created_by').prefetch_related('items__product')
     ```

---

## 4. Code Cleanliness & Maintenance

1. **No Unused Imports**: Keep imports organized (Standard library → Django → Third-party → Local app).
2. **No Duplicate URL Names**: URL names must be unique across the project to ensure unambiguous `reverse()` lookups.
3. **No Swallowed Exceptions**: Never use bare `except:` or empty `pass` blocks. Log errors with Python's `logging` module or surface user-friendly validation errors.
4. **Preserve Documentation Integrity**: When modifying business rules, models, or permissions, update the authoritative documentation in `docs/` simultaneously.



---

## Multi-Select Filter & Chart Coding Standards

1. **Multi-Select Query Parsing**: Always parse multi-value filter parameters via `master_data.filter_utils.parse_multi_int` / `parse_multi_str` (accepting single, repeated, comma-separated, and `[]` formats). Always intersect parsed IDs against `ScopeResolutionService` (fail closed with `qs.none()` on unauthorized IDs).
2. **Unified UI Component**: Use `templates/components/choice_multiselect.html` (with `{% make_choice_options %}` when building option dicts in templates) for all multi-select filters. Use `search_url` (remote AJAX with debounce + `AbortController`, `Select All` disabled) for large unbounded datasets (customers, suppliers). Never re-introduce `static/js/account_type_multiselect.js` (retired).
3. **Export Parity**: Every list view's Excel export MUST share the exact same filter pipeline helper (or mirror every multi-select parameter identically) and use `?{{ request.GET.urlencode }}` in export toolbar links so multi-value query params are never truncated to a single scalar.
4. **Search Form Hidden Inputs**: When a list page has a separate top search `<form>` alongside a filter drawer, emit one `<input type="hidden" name="param" value="...">` per selected item (`{% for v in selected_values %}`), never a single scalar hidden input.
5. **ECharts Mounting**: Always mount ECharts instances through `window.ERPCharts.mount(el, getOption, { onClick })` (`static/js/erp_charts.js`), wrap chart cards with `min-w-0 overflow-hidden`, set `touch-action: pan-y` on mobile pie/donut canvases, and set `tooltip.confine: true`.
6. **Financial Deletion/Editing**: Never call `.delete()` directly on financial HR models (`PayrollRun`, `EmployeeAdvance`) from views or Django Admin. Always route through `@transaction.atomic` + `select_for_update()` service methods preserving immutable `VaultTransaction` and `JournalEntry` rows.

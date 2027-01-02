# API & AJAX Reference

This document provides specifications for the JSON and AJAX endpoints exposed by WEA Pharma ERP.

---

## 1. Authentication and Authorization

All API endpoints require active session authentication (`request.user.is_authenticated`).
Unauthorized requests return HTTP 401 Unauthorized or HTTP 403 Forbidden with `{ "error": "غير مصرح" }`.

---

## 2. Customer & Area Endpoints

### 2.1 Customer Search (`customers_search_api`)
- **URLs**:
  - `/contacts/api/search/`
  - `/api/customers/search/` (Global Parity Alias)
  - `/api/v1/visits/contacts/list` (Reference ERP Alias)
- **Method**: `GET` or `POST`
- **Scoping**: Excludes `status='inactive'` and strictly scopes via `get_visit_eligible_contacts_queryset(qs, request.user)`.
- **Query Parameters**:
  - `q` (string, optional): Arabic-normalized text search across `name`, `code`, `mobile`, `specialty`, and numeric `serial_num` (`area__name` and `brick__name` are excluded; no area/brick query parameters are accepted).
  - `id` (integer, optional): Fetch exact contact record by ID within DataScope.
  - `customers_only` (`1` / `true`, optional) or `status=customer`: Restricts results strictly to canonical `status='customer'` contacts (excludes `lead` and `inactive`; used by unplanned visit creation).
  - `limit` (integer, optional, default `100`): Maximum returned rows.
- **Response Format**:
  ```json
  {
    "results": [
      {
        "id": 104,
        "text": "صيدلية النور • CUST-00104",
        "name": "صيدلية النور",
        "code": "CUST-00104",
        "account_type": "pharmacy",
        "area_name": "القاهرة",
        "brick_name": "مدينة نصر",
        "latitude": 30.0543,
        "longitude": 31.3412,
        "default_address_id": 210,
        "addresses": [
          {
            "id": 210,
            "title": "الفرع الرئيسي",
            "is_main": true,
            "area_name": "القاهرة",
            "brick_name": "مدينة نصر",
            "street_address": "شارع عباس العقاد",
            "full_text": "القاهرة - مدينة نصر - شارع عباس العقاد",
            "latitude": 30.0543,
            "longitude": 31.3412,
            "has_location": true
          }
        ]
      }
    ],
    "count": 1,
    "total": 1,
    "total_count": 1
  }
  ```

### 2.2 Subareas / Bricks API (`get_subareas`)
- **URL**: `/contacts/api/subareas/` (URL name: `contact_subareas_api`)
- **Method**: `GET`
- **Permission**: `@require_permission(['contacts:contacts/list', 'contacts:contacts/create', 'contacts:contacts/edit', 'contacts:contacts/view', 'activities:visits/create'])`
- **Query Parameters**:
  - `area_id` (integer, canonical; fallback `parent_id`): ID of the parent governorate within the user's scoped `governorates` choices. Invalid or out-of-scope IDs return `{"subareas": []}` without leaking existence.
- **Response Format**:
  ```json
  {
    "subareas": [
      {
        "id": 12,
        "name": "حي الدقي"
      }
    ]
  }
  ```

### 2.2b Contact Addresses AJAX CRUD (`contact_add_address`, `contact_edit_address`, `contact_delete_address`)
- **Add**: `POST /contacts/<pk>/addresses/add/` (`contacts:contacts/edit` + object manage scope)
- **Edit**: `POST /contacts/<pk>/addresses/<address_id>/edit/` (`contacts:contacts/edit` + object manage scope)
- **Delete**: `POST /contacts/<pk>/addresses/<address_id>/delete/` (`contacts:contacts/delete_address` + object `delete` DataScope; main addresses `is_main=True` are strictly protected from deletion; logs `CONTACT_ADDRESS_DELETED` + `ContactActivity` atomically)
- **Form Body**: `title`, `area_id` (fallback `area`), `brick_id` (fallback `brick`/`sub_area`), `street_address`, `is_main`, `latitude`, `longitude`.
- **Validation**: Shared `_resolve_and_validate_address_location` enforces scoped Governorate & Brick choices with uniform 400 error responses (zero existence leaks) and strict `brick.parent_id == area.id` consistency.
- **AJAX Success Response**: `{"success": true, "message": "...", "address_id": 5, "can_delete_address": true, "address": {"id": 5, "title": "...", "can_delete": true, "delete_url": "...", "area_id": 1, "area_name": "القاهرة", "brick_id": 12, "brick_name": "مدينة نصر", "location_display": "القاهرة | مدينة نصر", ...}, "addresses": [...], "addresses_count": 2}`.

### 2.2c Contact Detail Paginated Visits & Unified Timeline APIs (`contact_visits_api`, `contact_timeline_events`)
- **Visits API**: `GET /contacts/<pk>/visits/api/` (`contacts:contacts/view` + `contact` scope + `activities:visits/list` + `'visit'` DataScope). Query params: `page`, `per_page` (default 15, max 50), `status`, `approval_status`, `outcome` (`counted`|`unsuccessful`|`unknown`), `date_from`, `date_to`. Returns `{visits: [{id, serial_num, date, date_display, time, duration, notes, qa_list, outcome, outcome_eligibility, status, status_label, approval_status, approval_label, owner, template, is_planned, detail_url}], page, total_pages, total_count, has_next, has_previous}`.
- **Unified Timeline API**: `GET /contacts/<pk>/timeline/events/` (`contacts:contacts/view` + `contact` scope; each cross-module source independently gated by its Role Settings list/view permission and `get_scoped_queryset`). Query params: `q`, `activity_type`, `actor`, `date_from`, `date_to`, `page`, `per_page`. Returns `{events: [{id, event_key, activity_type, type_label, source_module, title, notes, performed_by, status, status_label, amount, url, icon, color, created_at, date_formatted}], page, total_pages, total_count, has_next, has_previous}`.

### 2.3 Contact Communication Methods CRUD
- **Add**: `POST /contacts/<pk>/communication-methods/add/`
  - Body: `method_type` (mobile, phone, email, whatsapp, website, other), `value`, `label`, `is_primary`.
  - AJAX response: `{"success": true, "method": {...}}`.
- **Edit**: `POST /contacts/<pk>/communication-methods/<method_id>/edit/`
  - Body: `method_type`, `value`, `label`, `is_primary`.
  - AJAX response: `{"success": true, "method": {...}}`.
- **Delete**: `POST /contacts/<pk>/communication-methods/<method_id>/delete/`
  - AJAX response: `{"success": true, "deleted_id": ...}`.

### 2.4 Egyptian Geocoding Search Proxy (`geocoding_search_api`)
- **URL**: `/api/geocoding/search/`
- **Method**: `GET`
- **Permission**: Login required (`@login_required`)
- **Query Parameters**:
  - `q` (string, required): Location or area search term.
- **Response Format**:
  ```json
  {
    "results": [
      {
        "lat": 30.0444,
        "lon": 31.2357,
        "display_name": "الدقي، محافظة الجيزة، مصر",
        "address": {
          "road": "شارع مصدق",
          "suburb": "الدقي",
          "city": "الجيزة",
          "state": "محافظة الجيزة",
          "country": "مصر"
        }
      }
    ]
  }
  ```

### 2.5 Scoped Area & Brick Multiselect APIs
- **Contacts Areas / Bricks**:
  - `GET /contacts/api/areas/?q=...` (`contacts_search_areas_api`)
  - `GET /contacts/api/bricks/?q=...&main_area=...` (`contacts_search_bricks_api`)
- **Planned Visits Areas / Bricks**:
  - `GET /planned-visits/api/areas/?q=...` (`planned_visits_search_areas_api`)
  - `GET /planned-visits/api/bricks/?q=...&main_area=...` (`planned_visits_search_bricks_api`)
- **Behavior**:
  - Opening either multiselect with empty `q` immediately returns authorized choices up to safe limits.
  - Passing `main_area` restricts Bricks to children within selected Main Areas (still strictly intersected with user scope).
  - Without `main_area`, returns all Bricks within the user's authorized scope without expanding a rep's brick to sibling bricks in the same governorate.

---

## 3. Activities & Visits Endpoints

### 3.1 Visit Duplicate Check (`visit_check_duplicate_api`)
- **URLs**: `/visits/api/check-duplicate/` and `/activities/visits/api/check-duplicate/`
- **Method**: `GET`
- **Permission**: `@require_permission('activities:visits/create')`
- **Query Parameters**:
  - `customer_id` (integer, required): Target client ID.
  - `date` (string `YYYY-MM-DD`, required): Scheduled visit date.
- **Response Format**:
  ```json
  {
    "duplicate": true,
    "existing_visit_id": 412,
    "message": "توجد زيارة مسجلة بالفعل لهذا العميل في نفس التاريخ"
  }
  ```

### 3.2 Visit Plan Action Endpoint (`plan_action`)
- **URL**: `POST /planned-visits/plan/<pk>/action/<action>/` (or `/plans/<pk>/action/<action>/`)
- **Method**: `POST`
- **Actions**: `approve`, `disapprove`
- **Permission**: `@require_permission('activities:visits/approve')` plus scoped data access
- **Payload (`application/x-www-form-urlencoded` or JSON)**:
  - `approval_notes` (string, optional): Decision notes
- **Response Format**:
  ```json
  {
    "success": true,
    "approval_status": "approved",
    "message": "تم اعتماد الخطة رقم PLAN-20261117-0001 بنجاح (10 زيارات)."
  }
  ```

### 3.3 Planned Visits Selection, Filtering & Bulk Creation
- `GET /planned-visits/` & `GET /planned-visits/?action=select_all_ids` / `action=load_contacts`: supports `contact_status` (`customer` or `lead`; invalid values ignored and `inactive` always excluded) alongside search, account types, areas/bricks, category, and specialty within user DataScope. Returns `{ "success": true, "total_count": N, "contacts": [{"id": 1, "account_type": "..."}] }` across all filtered scoped results.
- `GET /planned-visits/?action=load_contacts&show_all=1`: returns all matching scoped contacts in one batch for "عرض جميع العملاء المؤهلين".
- `POST /planned-visits/bulk-add/`: atomically creates a `VisitPlan` entity (with unique `plan_id` and plan-level comment), `PlannedVisitDay`, `PlannedVisitItem`, and linked `Visit(status='planned', is_planned=True)` records. Individual visit-creation notifications are suppressed; only a single plan-level notification (`activities.plan_submitted`) is emitted per submission. Visits are created as `pending` approval if the creator lacks `activities:visits/approve`. Returns `plan_id`, `created_count`, and `created_visit_ids`.

### 3.4 Visit & Planned-Visit Item Deletion (`visit_delete`, `planned_visit_item_delete`)
- **Visit Delete URL**: `POST /visits/<pk>/delete/` (and `/activities/visits/<pk>/delete/`)
- **Permission**: Controlled strictly by `activities:visits/delete` (`can_delete_unended_visit`) plus object-level scope (`can_user_access_object(request.user, visit, 'delete')`), decoupled from `LocationSettings`. RBAC and DataScope checks run before exposing visit existence.
- **Behavior**: Deletes visits at any lifecycle stage (`planned`, `started`, `finished`, `cancelled`), removes associated `PlannedVisitItem` records (and empty parent `VisitPlan` rows), cleans up linked `ERPAttachment` and unshared `Visit.photo` files, preserves a full snapshot + `ApprovalAuditLog` history inside `SecurityAuditLog(action_type='VISIT_DELETED')`, and returns `{ "success": true, "message": "...", "redirect_url": "/visits/" }` for AJAX requests.
- **Planned-Visit Item Delete URL**: `POST /planned-visits/item/<pk>/delete/` (`activities:planned/manage` + item manage scope; if linked visit is started/finished, additionally requires `activities:visits/delete` + visit delete scope and executes the same atomic visit/attachment/audit cleanup regardless of `pending` approval status).

### 3.5 Visit Questionnaire Answers Update (`visit_update_answers`)
- **URLs**:
  - `POST /activities/visits/<pk>/update-answers/`
  - `POST /visits/<pk>/update-answers/` (Reference ERP Alias)
  - `POST /visits/<pk>/answers/edit/` (Legacy Alias)
- **Permissions Required**: `@require_permission(['activities:visits/edit_answers', 'activities:visits/edit'])` and `can_edit_visit_answers(request.user, visit)`
- **Restrictions**:
  - Visit must be ended (`visit.status == 'finished'` and `visit.ended_at is not None`). Editing answers on unended visits is strictly forbidden.
  - User must be the visit owner/creator (`visit.owner_id == request.user.id or visit.created_by_id == request.user.id`) or SuperAdmin.
- **Re-approval Behavior & Creator Edit Tracking**:
  - Supports `question_<id>` answers across all question types including `suggested_products` (with `<question>_present=1` marker for clearing multiselects) and legacy `detailed_products` (`detailed_products_present=1` when template has no `suggested_products` question).
  - Validates submitted product IDs against eligible sellable active products unioned with existing historical selections on that visit.
  - Updating answers triggers immediate re-approval (`approval_status = 'pending'`, `waiting_for_reapproval = True`, clears `approved_by`/`approved_at`), updates `last_edited_by`/`last_edited_at` (and `edited_by_creator=True` when `visit.created_by_id == request.user.id`), and writes readable diffs to `ApprovalAuditLog(action='answers_updated')` and `SecurityAuditLog(action='VISIT_ANSWERS_UPDATED')`.
- **Response Format**:
  - AJAX: `{ "success": true, "message": "تم تحديث إجابات الاستبيان بنجاح، والزيارة بانتظار إعادة الاعتماد" }`
  - Standard POST: Redirects to `/activities/visits/<pk>/` with success flash message.

### 3.6 Visit Action Workflow (`visit_action`)
- **URL**: `POST /activities/visits/<pk>/action/<action_type>/` (where `action_type` in `start`, `end`, `cancel`)
- **Method**: `POST`
- **Actions**:
  - `start`: Starts an unstarted visit (`status='planned'`).
    - Validates GPS coordinates against client coordinates within tolerance (unless `force_bypass_location` is submitted by a user with `activities:visits/bypass_gps` and a valid bypass reason when out of range or GPS is unavailable).
    - Enforces a single open visit (`status='started'`, `ended_at IS NULL`) per `visit.owner` across all roles.
    - Handles `stage='start_only'` check-in question answers.
    - Transitions `status='started'`, sets `started_at=now()`, `latitude`, `longitude`.
    - Both Agenda and Visit Detail view use this unified endpoint; direct unplanned creation via `POST /visits/create/` (without `planned_item_id`) executes this atomically inside `create_and_start_unplanned_visit`.
  - `end`: Ends an in-progress visit (`status='started'`).
    - Validates end GPS coordinates and completion questionnaire answers.
    - Transitions `status='finished'`, sets `ended_at=now()`.
    - Evaluates approval: if unplanned, or distance exception requested, or questionnaire answered, flags for approval (`pending`); if planned without exceptions, auto-approves (`approved`).
  - `cancel`: Legacy cancellation action (retained for backward compatibility; UI uses `/visits/<pk>/delete/` for visit removal).

### 3.7 Agreements CRUD & Lifecycle Endpoints
- **List & Filters**: `GET /activities/agreements/`
  - Scoped via `get_scoped_queryset(Agreement.objects.all(), request.user, 'agreement')`.
  - Filters: `customer`, `status` (`new`, `done`, `disapproved`), `amount_min`, `amount_max`, `date_from`, `date_to`, `governorate`, `brick`.
- **Status Action**: `POST /activities/agreements/<pk>/action/<action>/`
  - Actions: `done` (mark agreement done/completed), `reopen` (reopen to `new`).
  - Permission: `@require_permission('activities:agreements/approve')` and `can_user_access_object(request.user, agreement, action)`.
  - Anti-self-approval: Creators cannot approve or complete their own agreements.
- **Edit**: `GET|POST /activities/agreements/<pk>/edit/`
  - Permission: `@require_permission('activities:agreements/edit')`, `can_user_access_object(request.user, agreement, 'view'/'edit')`, and `agreement.status in ('new', 'disapproved')`.
- **Delete**: `POST /activities/agreements/<pk>/delete/`
  - Permission: `@require_permission('activities:agreements/delete')`, `can_user_access_object(request.user, agreement, 'view'/'delete')`, and `agreement.status in ('new', 'disapproved')`.
  - Removes linked `ERPAttachment` rows atomically and writes `AGREEMENT_DELETED` to `SecurityAuditLog`. Returns `{ "success": true, "redirect_url": "/agreements/" }` for AJAX callers (or HTTP 400 JSON if status is finalized).

### 3.8 Visits Templates API, Question Product Search & Creator-Edit Filter
- **Templates API (`visit_templates_api`)**: `GET /activities/api/templates/?contact_id=...`
  - Includes active questions (with `'suggested_products'`) and `suggested_products: [{id, name, sku_code}]` pool resolved via `VisitTemplate.get_suggested_products_pool()`. Each `suggested_products` question also includes `restrict_products` and its independent `allowed_products: [{id, name, sku_code}]` list.
- **Template Question Product Search API (`visit_template_products_search_api`)**: `GET /settings/visits/templates/api/products-search/?q=...&page=1&limit=25`
  - Permission-gated (`settings:visitsTemplates/manage`), paginated search over active+sellable products (`Product.get_eligible_for_visits()`) used by the Visit Template Question Builder modal for per-question product restrictions.
- **Visits List & Export Creator-Edit Filter**: `GET /visits/` and `GET /visits/export/`
  - Query parameter `edited_by_creator=yes|no` filters by `Visit.edited_by_creator` within `ScopeResolutionService` and combines cleanly with search, status, approval, date, area/brick, and pagination parameters.

---

## 4. Purchases & Sales Scoped Endpoints

### 4.1 Purchase Order Print & Export Protection
- **Print View**: `GET /purchases/orders/<pk>/print/`
  - Enforces `can_user_access_object(request.user, order, 'view')`. Attempts to access out-of-scope purchase orders return HTTP 403 Forbidden.
- **Export View**: `GET /purchases/orders/export/`
  - Applies `get_scoped_queryset(qs, request.user, 'purchaseorder')`. Exports only orders authorized within the user's module scope.
- **Split View**: `GET|POST /purchases/orders/<pk>/split/`
  - Enforces `can_user_access_object(request.user, order, 'edit')`. Out-of-scope access returns HTTP 403.
- **Create & Edit Views**: `POST /purchases/orders/create/` and `POST /purchases/orders/<pk>/edit/`
  - Enforces object-level access checks on submitted `supplier` (`can_user_access_object(request.user, supplier, 'view')`) and `warehouse` (`can_user_access_object(request.user, warehouse, 'operate')`).
- **Delete View**: `POST /purchases/orders/<pk>/delete/`
  - Permission: `@require_permission('purchases:orders/delete')` and `can_user_access_object(request.user, order, 'delete')`.
  - Verifies no payments, settled installments, or return orders exist before safely reversing stock, lot allocations, and vendor balance.
- **Payment Status Update**: `POST /purchases/orders/<pk>/update-payment-status/`
  - Permission: `@require_permission('purchases:orders/manage_payment_status')` and `can_user_access_object(request.user, order, 'edit')`.
  - Updates operational status (`credit`, `partial`, `paid`, `returned`) with `ApprovalAuditLog` and `SecurityAuditLog` entries.
- **Payment Request Redirection**: `GET /purchases/orders/payment-requests/create/`
  - Automatically redirects (HTTP 302) with query parameters (`?supplier=...&purchase_order=...`) to `/treasury/payments/create/`.

### 4.2 Sales Order Client & Warehouse Scoping, Payment Status Update, and Deletion
- **Create & Edit Views**: `POST /sales/orders/create/` and `POST /sales/orders/<pk>/edit/`
  - Enforces object-level access check on submitted `customer` (`can_user_access_object(request.user, customer, 'view')`). Prevents selecting clients outside the representative's assigned Brick or manager's assigned Main Area.
  - Enforces object-level access check on submitted `warehouse` (`can_user_access_object(request.user, warehouse, 'operate')`). Prevents unauthorized warehouse submissions.
  - Edit view blocks changes if collections exist (`order.collections.exists()`).
- **Delete View**: `POST /sales/orders/<pk>/delete/`
  - Permission: `@require_permission('sales:orders/delete')` and `can_user_access_object(request.user, order, 'delete')`.
  - Strictly blocks deletion if collections exist. Atomically restores deducted inventory, reverses customer account debt, deletes memo and transaction, and logs `SALES_ORDER_DELETED`.
- **Payment Status Update**: `POST /sales/orders/<int:pk>/update-payment-status/`
  - **Permission**: `@require_permission('sales:orders/manage_payment_status')`
  - **Scope**: validates `can_user_access_object(request.user, order, 'edit')`
  - **Payload (`application/x-www-form-urlencoded` or JSON)**:
    - `payment_status` (string, required): `credit` (آجل), `partial` (جزئي), `paid` (مدفوع بالكامل), `returned` (مرتجع)
    - `notes` (string, optional): Update note
  - **Response Format**:
    ```json
    {
      "success": true,
      "payment_status": "paid",
      "payment_status_display": "مدفوع بالكامل",
      "message": "تم تحديث حالة السداد بنجاح"
    }
    ```

### 4.3 Sales Return Order APIs
- **Delete View**: `POST /sales/returns/<pk>/delete/`
  - Permission: `@require_permission('sales:returns/delete')` and `can_user_access_object(request.user, return_order, 'delete')`.
  - Atomically deducts restocked inventory, reverts customer credit, deletes memo and transaction, and logs `SALES_RETURN_DELETED`.
- **Eligible Delivered Orders API**: `GET /sales/api/eligible-orders/`
  - **Permission**: `@require_permission(['sales:returns/create', 'sales:orders/view', 'sales:orders/list'])`, scoped via `get_scoped_queryset(..., 'salesorder')`.
  - **Query Parameters**:
    - `customer_id` (integer, optional): Filter orders by customer ID.
    - `q` (string, optional): Search query (order number, customer name).
  - **Response Format**:
    ```json
    {
      "results": [
        {
          "id": 142,
          "order_number": "SO-501",
          "customer_name": "صيدلية السلامة",
          "customer_id": 88,
          "warehouse_id": 3,
          "warehouse_name": "مخزن القاهرة الرئيسي",
          "order_date": "2026-11-10",
          "grand_total": "4800.00"
        }
      ]
    }
    ```
- **Order Details for Return API**:
  - **URLs**: `GET /sales/api/orders/<int:order_id>/return-details/` and `GET /sales/api/order-details/<int:order_id>/`
  - **Permission**: `@require_permission(['sales:returns/create', 'sales:orders/view', 'sales:orders/list'])`, validates object-level access (`can_user_access_object(..., 'view')`).
  - **Response Format**:
    ```json
    {
      "order_id": 142,
      "order_number": "SO-501",
      "customer_id": 88,
      "customer_name": "صيدلية السلامة",
      "warehouse_id": 3,
      "warehouse_name": "مخزن القاهرة الرئيسي",
      "items": [
        {
          "product_id": 10,
          "product_name": "بانادول إكسترا",
          "product_code": "PAN-EXT-500",
          "original_quantity": 50.0,
          "returned_quantity": 10.0,
          "remaining_returnable": 40.0,
          "unit_price": 45.0,
          "discount": 0.0,
          "tax_rate": 14.0
        }
      ]
    }
    ```

### 4.4 Purchase Return Order APIs
- **Delete View**: `POST /purchases/returns/<pk>/delete/`
  - Permission: `@require_permission('purchases:returns/delete')` and `can_user_access_object(request.user, return_order, 'delete')`.
  - Atomically restores deducted stock and lot quantities to the warehouse, restores vendor accounts payable balance, deletes debit transaction and memo, and logs `PURCHASE_RETURN_DELETED`.
- **Order Details for Return API**: `GET /purchases/api/orders/<int:order_id>/return-details/`
  - **Permission**: `@login_required`, validates object-level access (`can_user_access_object(..., 'view')`).
  - **Response Format**:
    ```json
    {
      "order_id": 42,
      "order_number": "PO-202611-001",
      "supplier_id": 5,
      "supplier_name": "شركة الأدوية المتحدة",
      "warehouse_id": 2,
      "warehouse_name": "المخزن المركزي",
      "items": [
        {
          "product_id": 10,
          "product_name": "بانادول إكسترا",
          "product_code": "PAN-EXT-500",
          "original_quantity": 100.0,
          "returned_quantity": 20.0,
          "remaining_returnable": 80.0,
          "unit_cost": 25.5
        }
      ]
    }
    ```

### 4.5 Inventory Stock API
- **Warehouse Available Stock API**: `GET /inventory/api/warehouse-stock/?warehouse_id=<id>`
  - **URL**: `/inventory/api/warehouse-stock/`
  - **Permission**: `@login_required`, validates object-level access (`can_user_access_object(request.user, warehouse, 'view')`).
  - **Query Parameters**:
    - `warehouse_id` (integer, required): ID of the warehouse.
  - **Response Format**:
    ```json
    {
      "warehouse_id": 2,
      "warehouse_name": "المخزن المركزي",
      "count": 15,
      "products": {
        "10": {
          "product_name": "بانادول إكسترا",
          "sku_code": "PAN-EXT-500",
          "qty_available": 120.0,
          "qty_on_hand": 120.0,
          "qty_reserved": 0.0
        }
      }
    }
    ```

### 4.6 Warehouse CRUD Endpoints
- **Warehouse Create**: `GET|POST /inventory/warehouses/add/`
  - **Permission**: `inventory:warehouses/manage`
  - **POST Payload**: `name`, `code`, `area`, `address`, `assigned_user`, `manager`, `latitude`, `longitude`, `is_main`, `is_rep_warehouse`, `is_active`
- **Warehouse Edit**: `GET|POST /inventory/warehouses/<pk>/edit/`
  - **Permission**: `inventory:warehouses/manage` + `can_user_access_object(request.user, warehouse, 'edit')`
- **Warehouse Delete**: `POST /inventory/warehouses/<pk>/delete/`
  - **Permission**: `inventory:warehouses/delete` (or `manage`) + `can_user_access_object(request.user, warehouse, 'delete')`
  - Validates stock on hand = 0, no memos, transfers, or orders.

### 4.7 Vault CRUD Endpoints
- **Vault Create**: `GET|POST /treasury/vaults/add/`
  - **Permission**: `treasury:vaults/manage`
  - **POST Payload**: `name`, `vault_type`, `area`, `assigned_user`, `initial_balance`, `is_rep_vault`, `is_active`
  - Posts initial opening balance transaction atomically if `initial_balance > 0`.
- **Vault Edit**: `GET|POST /treasury/vaults/<pk>/edit/`
  - **Permission**: `treasury:vaults/manage` + `can_user_access_object(request.user, vault, 'edit')`
- **Vault Delete**: `POST /treasury/vaults/<pk>/delete/`
  - **Permission**: `treasury:vaults/delete` (or `manage`) + `can_user_access_object(request.user, vault, 'delete')`
  - Validates current balance = 0, no transactions, vendor payments, or collections.

---

## 5. Settings & Operational Endpoints

### 4.1 Geofence Settings API (`geofence_settings_api`)
- **URL**: `/settings/api/geofence/`
- **Method**: `GET` / `POST`
- **Permission**: `@require_super_admin`
- **Response Format (GET)**:
  ```json
  {
    "tolerance": 300,
    "verify_visits": true,
    "verify_unplanned_visit_distance": true,
    "verify_end_visit_distance": true,
    "allow_template_distance_override": true
  }
  ```

### 4.2 Purchase Order Status AJAX (`purchase_order_update_status_ajax`)
- **URL**: `/purchases/orders/update-status/`
- **Method**: `POST`
- **Permission**: `@require_permission('purchases:orders/approve')`
- **Payload**:
  - `order_id` (integer, required)
  - `status` (string, required)
- **Response Format**:
  ```json
  {
    "success": true,
    "new_status": "approved",
    "message": "تم اعتماد طلب الشراء بنجاح"
  }
  ```

---

## 6. Performance, Report Groups & Reports Endpoints

All performance and reporting views provide standard OpenXML Excel downloads (`.xlsx`) with formula-injection protection (`sanitize_excel_cell`), `CompanyProfile` headers, and formatted print views, strictly respecting the requester's `ScopeResolutionService` data scope:

### 6.1 Performance Overview AJAX & Selective Export Endpoints
- **Scoped Accounts Drill-Down API**: `GET /performance/overview/accounts-api/` (`performance_overview_accounts_api`)
  - **Permission**: `performance:overview/view`
  - **Query Parameters**: Standard performance filters (`period`, `start_date`, `end_date`, `rep`, `area`, `brick`, `account_status` [default `'customer'`, supports `'all'` | `'customer'` | `'lead'`], `account_type`, `group`, `contact`) plus `tab` (`visited` | `unvisited` | `all`), `q` (Arabic-normalized search), `sort` (`visits_desc` | `visits_asc` | `name_asc` | `name_desc` | `last_visit_desc`), `page`, `per_page` (max `100`).
  - **Response**: `{ "success": true, "tab": "...", "page": 1, "num_pages": P, "per_page": 25, "total_count": C, "has_previous": false, "has_next": true, "rows": [...] }`.
- **Scoped Performance Contact Smart Search**: `GET /performance/overview/contacts-search/?q=...` (`performance_contacts_search_api`)
  - **Permission**: `performance:overview/view`
  - **Response**: `{ "results": [{ "id": 1, "name": "...", "code": "...", "account_type": "...", "status": "customer", "location": "..." }] }`.
- **Performance Overview Selective Multi-Sheet Export**: `GET /performance/overview/export/` (`performance_overview_export`)
  - **Permission**: `performance:overview/export`
  - **Query Parameters**: All performance overview filters plus optional `selective=1` and repeated `sections=` values from `summary`, `groups`, `daily`, `visited`, `unvisited`, `all_eligible`, `visits` (omitting `selective=1` exports default sections: `summary`, `groups`, `daily`, `visited`, `unvisited`). Enforces maximum 732-day export window and logs `SecurityAuditLog(action_type='REPORT_EXPORTED')`.

### 6.2 Configurable Account-Type Report Groups Settings Endpoints
- `GET /settings/report-groups/` (`report_groups_settings`) — Permission: `settings:reportGroups/manage`
- `POST /settings/report-groups/add/` (`report_group_create`) — Creates an exclusive `AccountTypeReportGroup` + `REPORT_GROUP_CREATED` audit log.
- `POST /settings/report-groups/<int:pk>/edit/` (`report_group_edit`) — Updates name, icon, display order, active flag, and exclusive `account_types` + `REPORT_GROUP_UPDATED`.
- `POST /settings/report-groups/<int:pk>/toggle/` (`report_group_toggle`) — Toggles `is_active` (re-validating exclusivity on re-activation) + `REPORT_GROUP_TOGGLED`.
- `POST /settings/report-groups/<int:pk>/reorder/` (`report_group_reorder`) — Moves display order `up` or `down` + `REPORT_GROUP_REORDERED`.
- `POST /settings/report-groups/<int:pk>/delete/` (`report_group_delete`) — Deletes group + `REPORT_GROUP_DELETED`.

### 6.3 Previous Visit Overview & Collection Statement PDF Endpoints

#### Previous Visit Information API
- **`GET /visits/api/previous-visit/`** (alias: `/activities/visits/api/previous-visit/`, URL name: `visit_previous_info_api`)
  - **Permissions**: Any of `activities:visits/create`, `activities:visits/view`, `activities:visits/list`, `activities:planned/list`.
  - **Query Parameters**:
    - `contact_id` (required integer; also accepts `contact`)
    - `exclude_visit_id` (optional integer; excludes the current visit when starting a planned visit)
  - **Security & DataScope**: Validates contact access first (`can_user_access_contact_for_visit` or `can_user_access_object(contact, 'view')`) and independently applies `ScopeResolutionService.get_scoped_queryset(..., 'visit', 'view')`. Returns non-disclosing `{"has_previous": false, "visit": null}` for missing, malformed, or out-of-scope contacts (never HTTP 500).
  - **Response (`200 OK`)**:
    ```json
    {
      "has_previous": true,
      "visit": {
        "id": 42,
        "serial_num": 1085,
        "date": "2026-12-20",
        "outcome_eligibility": "counted",
        "outcome_label": "زيارة ناجحة",
        "outcome_tone": "emerald",
        "template_name": "قالب زيارة طبيب",
        "owner_name": "أحمد محمد",
        "contact_name": "د. حسام",
        "notes": "متابعة العينات",
        "notes_excerpt": "متابعة العينات",
        "qa_list": [{"question_text": "...", "answer": "...", "question_type": "text", "order": 1}],
        "answers_count": 1,
        "detail_url": "/visits/42/"
      }
    }
    ```

#### Single Collection Statement PDF
- **`GET /sales/collections/<int:pk>/pdf/`** (URL name: `collection_pdf`)
  - **Permission**: `sales:collections/pdf` + `collection` view DataScope + `can_user_access_object(collection, 'view')` (HTTP 403 without permission; HTTP 404 outside DataScope).
  - **Query Parameters**:
    - `format`: `simple` (default) | `detailed`
    - `download`: `0` (inline preview, default) | `1` (attachment download)
    - `include_company_info`: `1` (default) | `0`
    - `include_signatures`: `0` (default) | `1`
    - `include_customer_balance`: `0` (default) | `1` (honored only if caller holds `sales:customers/accounting` and `CustomerAccount` view scope)
  - **Audit**: Logs `SecurityAuditLog(action_type='PDF_GENERATED', module='sales')`.

#### Filtered Collections List Statement PDF
- **`GET /sales/collections/pdf/`** (URL name: `collections_list_pdf`)
  - **Permission**: `sales:collections/pdf` + `collection` view DataScope.
  - **Query Parameters**: Preserves all `_apply_collections_list_filters` parameters (`search`, `customer`, `vault`, `payment_method`, `main_area`, `brick`, `created_by`, `responsible_user`, `date_preset`, `date_from`, `date_to`, etc.) plus `format=simple|detailed` and `download=0|1`.
  - **Output**: A4 Portrait (`simple`) or A4 Landscape with Vault × Payment Method breakdown (`detailed`), excluding reversed collections from active totals, respecting `DEFAULT_MAX_PDF_ROWS=2500`, and logging `PDF_GENERATED`.

*(Note: Legacy `/performance/{analysis,daily,detailed}/export/` and legacy 8 standalone report endpoints `/reports/{ar-aging,trial-balance,net-sales,customer-360,item-sales-by-customer,delivery-stock,item-purchases,agreements-roi}/*` have been retired and replaced by `/performance/overview/export/` and the composable `/reports/<slug>/export/` engine.)*

---

## 7. Smart Search Combobox Endpoints (`Sales`, `Purchases`, `Treasury`)

All smart-search endpoints enforce `@require_permission([...])`, use `ScopeResolutionService.get_scoped_choices(...)`, normalize Arabic queries via `master_data.search_utils.filter_by_arabic_search`, clamp `limit` (`1..50`, default `30`), and return `{"results": [...], "count": <int>}`. Background requests include `X-Skip-Global-Loader: 1` (and matching paths in `templates/layouts/base.html`).

### 7.1 Sales Smart Search & Customer Accounting Endpoints
- `GET /sales/api/search/customers/?q=<query>&scope_model=<optional>&limit=30` (`sales_customers_search_api`)
  - **Permissions**: `sales:orders/list`, `sales:orders/create`, `sales:orders/edit`, `sales:collections/list`, `sales:collections/create`, `sales:returns/list`, `sales:customers/transactions`, `sales:customers/accounting`
  - **Scope**: Active (`status != 'inactive'`, `is_customer=True`) scoped via `ScopeResolutionService.get_scoped_choices(user, 'customers', 'sales')`. Passing `scope_model=customeraccount` scopes results to customers present in `get_scoped_queryset(CustomerAccount.objects.all(), user, 'customeraccount')`.
  - **Fields searched**: Normalized `name`, `area__name`, `brick__name` + raw `code`, `mobile`, `serial_num` (plus exact numeric `serial_num`).
  - **Item keys**: `id`, `text`, `name`, `serial_num`, `code`, `mobile`, `area`, `brick`, `subtext`
- `GET /sales/api/search/orders/?customer=<id>&q=<query>&unpaid_only=1&limit=50` (`sales_orders_search_api`)
  - **Permissions**: `sales:collections/create`, `sales:collections/list`, `sales:orders/list`, `sales:returns/create`
  - **Scope**: Uses `SalesOrder.with_payment_totals(...)` (SQL-annotated paid totals eliminating N+1 queries) and `get_scoped_queryset(..., user, 'salesorder')`; filters out cancelled/rejected orders and optionally unpaid (`unpaid_only=1`) and by `customer`.
  - **Item keys**: `id`, `order_number`, `customer_id`, `grand_total`, `outstanding_balance`, `due_date`, `text`, `subtext`
- `GET /sales/api/search/warehouses/?q=<query>&limit=30` (`sales_warehouses_search_api`)
  - **Permissions**: `sales:orders/list`, `sales:orders/create`, `sales:orders/edit`, `sales:returns/create`
  - **Item keys**: `id`, `text`, `name`, `code`, `subtext`
- `GET /sales/api/search/vaults/?q=<query>&limit=30` (`sales_vaults_search_api`)
  - **Permissions**: `sales:collections/list`, `sales:collections/create`
  - **Item keys**: `id`, `text`, `name`, `serial_num`, `balance`, `subtext`
- **Customer Accounts & Transactions Exports**:
  - `GET /sales/customers/accounts/export/?search=...&customer=...&area=...` (`accounting_customers_export`) — Permission: `sales:customers/accounting_export`
  - `GET /sales/customer-transactions/export/?search=...&customer_id=...&type=...` (`customer_transactions_export`) — Permission: `sales:customers/transactions_export`

### 7.2 Purchases & Treasury Smart Search Endpoints
- `GET /purchases/api/search/suppliers/?q=<query>&limit=30` (`purchases_suppliers_search_api`)
  - **Permissions**: `purchases:orders/*`, `purchases:returns/*`, `treasury:payments/*`, `treasury:payment_requests/*`, `treasury:vendors/*`
  - **Scope**: Active (`status != 'inactive'`, `is_supplier=True`) scoped via `ScopeResolutionService.get_scoped_choices(user, 'suppliers', 'purchases')`, including corporate company-area suppliers (`is_supplier=True, area__is_company_area=True`) while keeping territorial suppliers isolated by area/brick.
- `GET /purchases/api/search/warehouses/?q=<query>&limit=30` (`purchases_warehouses_search_api`)
  - **Permissions**: `purchases:orders/list`, `purchases:orders/create`, `purchases:orders/edit`, `purchases:returns/create`
- `GET /purchases/api/search/vaults/?q=<query>&limit=30` (`purchases_vaults_search_api`)
  - **Permissions**: `treasury:payments/*`, `treasury:payment_requests/*`, `treasury:vaults/view`, `treasury:vaults/transfer`, `treasury:transactions/list`, `treasury:transactions/create`

---

## 8. Unified List Smart Search & New Export Endpoints

- **List Search Suggestions**: `GET /api/list-suggestions/?module=<module>&q=<query>&limit=10` (`list_suggestions_api`)
  - **Modules**: `sales_orders`, `sales_returns`, `collections`, `customers`, `purchase_orders`, `purchase_returns`, `products`, `inventory_stocks`, `inventory_memos`, `product_transfers`, `warehouses`, `vaults`, `visits`, `agreements`, `users`, `vendor_payments`, `vendor_payment_requests`, `vendor_transactions`, `categories`, `roles`, `audit_logs`.
  - **Security**: Enforces module read permission (`403` on unauthorized), `get_scoped_queryset`, and Arabic-normalized partial matching.
- **Additional Scoped Excel Exports**:
  - `GET /accounts/users/export/` (`users_export`, `users:users/export`)
  - `GET /accounts/audit-logs/export/` (`audit_logs_export`, `settings:auditLogs/export`)
  - `GET /catalog/categories/export/` (`categories_export`, `catalog:categories/export`)
  - `GET /inventory/warehouses/export/` (`warehouses_export`, `inventory:warehouses/export`)
  - `GET /inventory/memos/export/` (`inventory_memos_export`, `inventory:memos/export`)
  - `GET /inventory/transfers/export/` (`product_transfers_export`, `inventory:transfers/export`)
  - `GET /treasury/vaults/export/` (`vaults_export`, `treasury:vaults/export`)
  - `GET /treasury/vault-transactions/export/` (`vault_transactions_export`, `treasury:transactions/export`)
  - `GET /treasury/vendors/export/` (`accounting_vendors_export`, `treasury:vendors/accounting_export`)
  - `GET /treasury/vendor-transactions/export/` (`vendor_transactions_export`, `treasury:vendors/transactions_export`)




## Attachments, Storage & PDF Endpoints

- `GET/POST /settings/storage/` — SuperAdmin Cloudflare R2 pricing calculator & cleanup tools (`r2_storage_settings`).
- `POST /attachments/<model_key>/<int:object_id>/upload/` — Upload images/PDFs onto a scoped ERP record (`erp_attachment_upload`).
- `GET /attachments/<model_key>/<int:object_id>/list/` — JSON attachment list for modal display (`erp_attachment_list_json`).
- `GET /attachments/<int:pk>/view/` & `/attachments/<int:pk>/download/` — Protected inline/attachment file delivery (`erp_attachment_view`, `erp_attachment_download`).
- `POST /attachments/<int:pk>/delete/` — Reference-counted attachment deletion (`erp_attachment_delete`).
- `GET /sales/<int:pk>/pdf/` — Customizable Sales Order PDF (`sales_order_pdf`).
- `GET /sales/returns/<int:pk>/pdf/` — Customizable Sales Return PDF (`sales_return_order_pdf`).
- `GET /sales/customers/<int:pk>/statement/pdf/` — Customer Account Statement PDF (`customer_statement_pdf`).
- `GET /purchases/<int:pk>/pdf/` — Customizable Purchase Order PDF (`purchase_order_pdf`).
- `GET /purchases/returns/<int:pk>/pdf/` — Customizable Purchase Return PDF (`purchase_return_order_pdf`).
- `GET /purchases/vendors/<int:pk>/statement/pdf/` — Supplier Account Statement PDF (`vendor_statement_pdf`).

---

## 9. Collections Balance, Account Zeroing, Excel Import & Capacitor Notifications APIs

### 9.1 Collections & Vendor Payments Remaining Balance APIs
- `GET /sales/api/customer-balance/<int:pk>/` (`sales_customer_balance_api`) — DataScope-enforced customer account summary (`current_balance`, `overdue_balance`, `credit_limit`).
- `GET /sales/api/search/orders/?customer_id=<id>&unpaid_only=1` (`sales_orders_search_api`) — Returns scoped orders with accurate `outstanding_balance`, `paid_amount`, `returned_amount`, `payment_status`, `due_date`, and `customer_account` balance object (excludes paid/cancelled/rejected orders when `unpaid_only=1`).
- `GET /treasury/api/vendors/<int:pk>/balance/` (`treasury_vendor_balance_api`) — Scoped (`can_user_access_supplier`) authoritative `VendorAccount` balance with explicit direction (`payable` / `credit` / `zero`) and Arabic label (`مستحق للمورد (علينا)` / `رصيد دائن لنا لدى المورد`).
- `GET /purchases/api/search/orders/?supplier=<id>&unsettled=1` (`purchases_orders_search_api`) — Returns scoped non-cancelled/non-rejected purchase orders with `_annotated_remaining > 0`, including `grand_total`, `total_paid`, `total_returned`, `outstanding_balance`, and `due_date`.

### 9.2 Account Zeroing Endpoints (`POST` only)
- `POST /sales/customers/accounts/<int:pk>/zero/` (`accounting_customer_zero_balance`, permission `sales:customers/zero_balance`)
- `POST /treasury/vendors/<int:pk>/zero/` (`accounting_vendor_zero_balance`, permission `treasury:vendors/zero_balance`)

### 9.3 Global Excel Import & Additional Export Endpoints
- `GET/POST /excel/import/<entity>/` (`excel_import`), `GET /excel/import/<entity>/template/` (`excel_import_template`), `GET /excel/import/<entity>/errors/<batch_id>/` (`excel_import_errors`) — Supported entities: `contacts`, `products`, `categories`, `areas`, `warehouses`, `planned_visits`, `stock_adjustments`, `collections`, `vendor_payments`, `inventory_stock` (`users` strictly excluded with 404).
- Additional Excel Exports: `GET /accounts/roles/export/` (`roles_export`), `GET /settings/areas/export/` (`areas_export`), `GET /settings/expenses/export/` (`expenses_export`), `GET /settings/tickets/export/` (`tickets_export`), `GET /settings/requests/export/` (`requests_export`), `GET /settings/agreements/export/` (`agreements_types_export`), `GET /activities/settings/visits/templates/export/` (`visit_templates_export`), `GET /performance/overview/export/` (`performance_overview_export`).

### 9.4 Centralized Notifications APIs (Web & Capacitor Mobile Ready)
Base paths: `/api/v1/notifications/` (versioned mobile/Capacitor API) and `/notifications/api/` (web UI alias). Full integration guide: [`docs/notifications-deep-linking.md`](notifications-deep-linking.md).
- `GET /api/v1/notifications/?is_read=true|false&module=<key>&severity=<level>&page=1&page_size=20` — Paginated scoped inbox returning `results` (with `route_key`, `destination`, `module_label_ar`, `event_label_ar`, `severity_label_ar`) and `pagination`.
- `GET /api/v1/notifications/unread-count/` — Lightweight unread badge counter for 45s visibility-aware polling.
- `GET /api/v1/notifications/summary/?limit=12` — Combined unread count + latest items for header bell popover & mobile drawer.
- `GET /api/v1/notifications/<int:pk>/` — Single notification detail (recipient-isolated, `404` on IDOR).
- `POST /api/v1/notifications/<int:pk>/read/` — Mark single notification read.
- `POST /api/v1/notifications/read-all/` — Mark all (or `module` / `ids` subset) read.
- `POST /api/v1/notifications/devices/register/` — Register/update native Capacitor FCM device token (`device_token`, optional `device_uid`, `platform`, `provider` [`fcm` for both Android & iOS], `device_name`, `app_version`, `app_id`, `permission_status`).
- `POST /api/v1/notifications/devices/unregister/` — Deactivate device token on logout.
- `GET /api/v1/notifications/diagnostics/` — Authenticated user's masked registered devices, FCM server config status, and recent push delivery attempts.
- `POST /api/v1/notifications/test-push/` — Authenticated end-to-end test push to the user's own active registered device(s).
- `GET /notifications/<int:pk>/open/` — Canonical web & Capacitor deep-link gatekeeper (marks read, enforces RBAC + DataScope + target existence, redirects safely to destination or `/notifications/`).
- **Authentication Errors:** All `/api/v1/notifications/*` endpoints return `HTTP 401` JSON (`{"status": "error", "code": "authentication_required", "message": "...", "login_url": "/auth/login/"}`) when unauthenticated or session-expired.



## Redesigned Reports & Unified PDF/Excel Endpoints

- `GET /reports/` (`reports_hub`, perm `reports:hub/view`) — Active global report shortcuts.
- `GET /reports/contacts-search/?q=...` (`reports_contacts_search_api`, perm `reports:hub/view`) — Scoped live contact search JSON (`{results: [...]}`).
- `GET /reports/<slug>/` (`report_detail`, perm `reports:hub/view`) — Run active report with scoped query parameters (`period`, `start_date`, `end_date`, `rep`, `contact_id`, `account_status`, `area`, `brick`, `coverage_tab`, `export_groups`). Returns 404 if disabled.
- `GET /reports/<slug>/export/?export_format=pdf|excel&download=0|1` (`report_export`, perm `reports:hub/export`) — Unified PDF/Excel export with `MAX_EXPORT_RANGE_DAYS=732` guardrail and `REPORT_EXPORTED` audit log.
- `GET /performance/overview/export/?export_format=excel|pdf&sections=...&coverage_tab=all|visited|unvisited&export_groups=...` (`performance_overview_export`, perm `performance:overview/export`) — Upgraded selective Excel & PDF export with Account Group selection.
- `/settings/reports/` (`reports_settings_list`, `create`, `edit`, `toggle`, `delete`, perm `settings:reports/manage`) — Global report definition management.

---

## Phase 2 Endpoints (Vault Settlement, Gold Contacts, Controlled Plan Editing & Plan Copy)

### Vault Zero-Balance Settlement (`POST` only)
- `POST /treasury/vaults/<int:pk>/settle/` (`vault_settle`) — Requires explicit Role Settings permission `treasury:vaults/settle` + vault `settle` manage DataScope. Accepts `reason` (mandatory). Strictly zeroes balance to `0.00` (`VaultTransaction(transaction_type='settlement', reference_type='vault_zero_balance')`); rejects any forged target-balance parameter (`target_balance`, `new_balance`, `balance`, `current_balance`, `amount`) with HTTP `400` (AJAX) / error redirect (HTML).

### Contact Gold Toggle (`POST` only)
- `POST /contacts/<int:pk>/toggle-gold/` (`contact_toggle_gold`) — Requires `contacts:contacts/manage_gold` + contact manage DataScope. Toggles `Contact.is_gold`, writes `CONTACT_GOLD_UPDATED` audit log and `ContactActivity`. Returns JSON `{success, is_gold, message}` on AJAX.

### Controlled Plan Editing & Plan Copy (`activities` — Dedicated Pages)
- `POST /planned-visits/plan/<int:pk>/request-edit/` (`plan_request_edit`) — Non-approver submits `VisitPlanEditRequest` for any future/today plan (`approved`, `pending`, or `disapproved`).
- `POST /planned-visits/plan/<int:pk>/review-edit/` (`plan_review_edit_request`) — Approver (`activities:visits/approve` within scope) approves (`decision=approve`, disabling plan into `edit_status='editing'`) or rejects (`decision=reject`) a pending edit request.
- `GET/POST /planned-visits/plan/<int:pk>/edit/` (`plan_edit_page`) — Dedicated Edit Plan page (requires direct approver OR active controlled editing session). Reuses `area_brick_multiselect` and `account_type_multiselect` backed by plan-scoped autocomplete endpoints `GET /planned-visits/plan/<int:pk>/edit/api/search-areas/` (`plan_edit_search_areas_api`) and `.../search-bricks/` (`plan_edit_search_bricks_api`). All page filters operate **exclusively** on customers already belonging to that plan (`plan_customers ∩ applied_filters`, DB-level via `filter_plan_items_queryset`); hidden filtered-out items are never removed. Supports stale-revision protection (`expected_revision`), comment updates, atomic bulk removal/reordering, and an explicit separate modal search (`?action=search_add_contacts`) for adding eligible customers.
- `POST /planned-visits/plan/<int:pk>/finish-editing/` (`plan_finish_editing`) — Ends controlled edit session, increments `revision`, and returns plan to `approval_status='pending'`.
- `POST /planned-visits/plan/<int:pk>/cancel-editing/` (`plan_cancel_editing`) — Approver cancels an abandoned editing session.
- `GET/POST /planned-visits/plan/<int:pk>/copy/` (`plan_copy_page`, perm `activities:planned/copy`) — Dedicated Copy Plan page. Validates `source_plan` server-side within `activities` view scope; reuses `area_brick_multiselect` and `account_type_multiselect` backed by dual-scoped autocomplete endpoints `GET /planned-visits/plan/<int:pk>/copy/api/search-areas/` (`plan_copy_search_areas_api`) and `.../search-bricks/` (`plan_copy_search_bricks_api`). All filters operate **exclusively** on `source_plan_customers ∩ user_eligible_contacts ∩ applied_filters` (never exposing inaccessible customer names/IDs). Selection operates strictly on the currently filtered working set (no hidden cross-filter selections), supports bulk draft removal (without touching `source_plan`), and creates a brand-new plan owned by `request.user` (`copied_from=source_plan`) containing ONLY the explicitly selected visits.
- `POST /planned-visits/plan/<int:pk>/delete/` (`plan_delete`, perm `activities:visits/delete`) — Atomically deletes an entire `VisitPlan` and all its unexecuted planned visits within `delete` DataScope (`delete_visit_plan`), rejecting deletion atomically (`400`) if any associated visit has started or finished so historical execution records are preserved, and recording `VISIT_PLAN_DELETED` in `SecurityAuditLog`.
- `POST /planned-visits/item/<int:pk>/delete/` (`planned_visit_item_delete`, perm `activities:visits/delete`) — Direct planned-visit deletion from `/planned-visits/`; unconditionally requires `activities:visits/delete` + object-level DataScope for all planned visits (unstarted, started, or finished).

---

## Stage 1–6 Endpoints (Unsuccessful Visits, Unvisited Planning Filter, Collections & Manual Memos)

- `GET /performance/overview/unsuccessful-visits-api/?period=...&rep=...&q=...&page=...` (`performance_overview_unsuccessful_visits_api`, perm `performance:overview/view`) — Paginated scoped JSON drill-down of completed unsuccessful visits (`UNSUCCESSFUL_FINISHED_VISIT_Q`), supporting multi-rep `rep` query params and search without affecting counted visits or coverage.
- `GET /planned-visits/?action=load_contacts&unvisited_period=this_week|this_month|last_month|this_year|last_year|custom&unvisited_from=YYYY-MM-DD&unvisited_to=YYYY-MM-DD` — Filters visit-eligible bulk-planning customers using DB `~Exists` against scoped `COMPLETED_VISIT_Q` visits in `Africa/Cairo`.
- `POST /contacts/<int:pk>/addresses/add/` (`contact_add_address`, perm `contacts:contacts/edit`) — Supports AJAX JSON (`{success, message, address}`) and HTML form POST with scoped Governorate/Brick validation, auto-main on first address, and per-address GPS coordinates.
- `GET/POST /sales/collections/<int:pk>/edit/` (`collection_edit`, perm `sales:collections/edit`) — Edits `amount`, `collection_date`, `vault`, `payment_method`, `notes` (locking `customer` and `sales_order`) via `CollectionService.update_collection()`.
- `POST /sales/collections/<int:pk>/delete/` (`collection_delete`, perm `sales:collections/delete`) — Performs audited financial reversal (`CollectionService.reverse_collection(..., action_label='delete')`), preserving the immutable record.
- `GET/POST /inventory/memos/<int:pk>/edit/` (`inventory_memo_edit`, perm `inventory:memos/edit`) — Net-delta editing of standalone manual memos (`InventoryMemoService.update_memo()`); strictly rejects all 6 system-generated parent links and cancelled memos.
- `POST /inventory/memos/<int:pk>/reverse/` (`inventory_memo_reverse`, perm `inventory:memos/reverse`) — Reverses and cancels a standalone manual memo (`InventoryMemoService.reverse_memo()`).
- `POST /inventory/memos/<int:pk>/delete/` (`inventory_memo_delete`, perm `inventory:memos/delete`) — Reverses (only if `applied`, never double-reversing if `cancelled`) and deletes a standalone manual memo (`InventoryMemoService.delete_memo()`).
- `GET /inventory/api/warehouse-stock/?warehouse_id=<id>&edit_memo_id=<memo_id>` — Adds `own_order_qty` back into `effective_available` when editing an applied outward manual memo in the same warehouse.


## Additional Endpoints, Compatibility Aliases & Updated API Contracts

- **Sales & Purchase Return Edit Compatibility Aliases**:
  - `GET/POST /sales-return-orders/<int:pk>/edit/` (alias to `sales_return_order_edit`)
  - `GET/POST /purchase-return-orders/<int:pk>/edit/` (alias to `purchase_return_order_edit`)
- **Contacts Area/Brick Search & Subareas APIs**:
  - `GET /contacts/api/search-areas/?q=<text>&mode=view|manage` (`contacts_search_areas_api`, perms: `contacts:contacts/list|view|create|edit`) — Uses `filter_by_arabic_search` on `['name', 'code']` and respects `scope_type='manage'` when `mode=manage`.
  - `GET /contacts/api/search-bricks/?q=<text>&main_area=<id>&mode=view|manage` (`contacts_search_bricks_api`, perms: `contacts:contacts/list|view|create|edit`) — Arabic-normalized search filtered by parent Area and `mode`.
  - `GET /contacts/api/subareas/?area_id=<id>&mode=view|manage&contact_id=<id>&address_id=<id>` (`contact_subareas_api`) — Returns scoped bricks for `area_id`; when `contact_id` (+ optional `address_id`) is supplied and the user holds object-level `edit` scope on that contact, includes only that address's already-persisted brick under `area_id`.
- **Canonical Report Payload Contract (`per_rep_statistics` & `financial_per_rep_statistics`)**:
  - Automatically injected into `execute_report()` and `build_performance_overview_export_payload()` when >1 rep qualifies:
    `{ "key": "per_rep_statistics", "kind": "table", "title": "...", "columns": [...], "rows": [...], "summary_row": {...}, "footnote": "...", "rep_count": N }`.

---

## Collections Delete-Only, Vendor Payment Editing & Live Purchase Order Search API

- **Removed**: `POST /sales/collections/<int:pk>/reverse/` (`collection_reverse`). Use `POST /sales/collections/<int:pk>/delete/` (`collection_delete`, perm `sales:collections/delete`) for audited collection removal.
- **Added**: `GET/POST /treasury/payments/<int:pk>/edit/` (`vendor_payment_edit`, alias `/vendor-payments/<int:pk>/edit/`, perm `treasury:payments/edit`) — edits active `VendorPayment` fields including linked `purchase_order`, `vault`, `amount`, `payment_date`, `payment_method`, `reference_number`, `notes`, and attachments.
- **Enhanced `GET /purchases/api/search/orders/` (`purchases_orders_search_api`)**:
  - Permissions: `['purchases:orders/list', 'purchases:returns/create', 'treasury:payments/create', 'treasury:payments/edit']`.
  - New query params: `include_order_id` (ensures the currently linked PO appears even when remaining is `0.00`), `edit_payment_id` (excludes the payment being edited from `total_paid` to return authoritative `effective_remaining`).
  - Response fields include `order_date`, `status`, `status_display`, `supplier_name`, `effective_remaining`, `raw_outstanding_balance`.
- **Enhanced Balance APIs**:
  - `GET /sales/api/customer-balance/<int:pk>/` (`sales_customer_balance_api`) now returns live authoritative `current_balance`, `overdue_balance`, and `due_this_month_balance`.
  - `GET /treasury/api/vendors/<int:pk>/balance/` (`treasury_vendor_balance_api`) now returns live authoritative `current_balance` and `overdue_balance` (also permits `treasury:payments/edit`).


---

## Finance Customer Search API

### `GET /finance/api/customers/search/` (`accounting_customers_search_api`)
- **Permissions**: `accounting:expenses/create` OR `accounting:expenses/list`
- **DataScope**: `ScopeResolutionService.get_scoped_choices(request.user, 'customers', 'contacts', 'view')` (strictly `is_customer=True, status='customer'` within user's authorized scope).
- **Query Parameters**:
  - `q` / `search` (optional): Arabic-normalized search across `name`, `area__name`, `brick__name`, `code`, `mobile`, `serial_num`.
  - `limit` (optional): max returned items (via `parse_search_limit`).
- **Response (`200 OK`)**:
  ```json
  {
    "results": [{"id": 12, "text": "...", "subtext": "..."}],
    "count": 1,
    "total_count": 1
  }
  ```
- **Used by**: `templates/accounting/expense_create.html` and `templates/accounting/expenses_list.html` via `static/js/smart_select.js` (`data-smart-select="true" data-search-url`).


---

## 9. Accounts Geographic Search APIs & Multi-Select Query Parameters

### 9.1 Accounts-Authorized Geographic Autocomplete (`accounts/views.py`)
- `GET /settings/api/search-areas/?q=...` (`accounts_search_areas_api`)
  - **Permission**: `@require_permission('users:users/list')`
  - **Scope**: Scoped strictly via `ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'accounts')`.
  - **Response**: `{ "results": [{ "id": 1, "name": "القاهرة", "code": "CAI" }] }`
- `GET /settings/api/search-bricks/?q=...&main_area=1&main_area=2` (`accounts_search_bricks_api`)
  - **Permission**: `@require_permission('users:users/list')`
  - **Scope**: Intersects `main_area` against authorized governorates (fail-closed `{"results": []}` if unauthorized) and returns authorized child bricks.

### 9.2 Standardized Multi-Select Query Parameter Compatibility
All upgraded list, report, dashboard, AJAX, and export endpoints accept any of the following equivalent multi-value formats seamlessly:
- Single value: `?category=HH`
- Repeated params (canonical UI submission): `?category=HH&category=HM`
- Comma-separated: `?category=HH,HM`
- Bracketed array: `?category[]=HH&category[]=HM`

### 9.3 Finance Dashboard `dates_meta` & Drill-Down Parameters
- `FinancialDashboardService.get_dashboard_data()` exposes `chart_payload.dates_meta` (`[{label, start_date, end_date}, ...]`) so clicking any bar on `#finCashflowChart` navigates to `/finance/dashboard/` filtered to `[start_date, end_date]` (`preset=custom`) while preserving all active multi-select filters via `URLSearchParams`.
- Expense Donut click navigation replaces `expense_type` cleanly via `URLSearchParams` (preserving multiple `vault`, `responsible_user`, `main_area`, `brick` values) and suppresses navigation on the aggregated `أخرى` bucket (categories beyond top 12) or when the user lacks `accounting:expenses/list`.

### 9.4 HR Payroll Deletion & Advance Lifecycle Endpoints
- `POST /hr/payroll/<pk>/delete/` (`hr_payroll_delete`, `hr:payroll/delete` + manage DataScope): status-aware atomic deletion (`reason` required for non-draft runs).
- `POST /hr/advances/<pk>/delete/` (`hr_advance_delete`, `hr:advances/delete` + manage DataScope): 7-status atomic deletion including one-step cash-repaid unwinding; blocks with Arabic error naming `run_code` if linked to finalized payroll or EOS settlement.
- `GET|POST /hr/advances/<pk>/edit/` (`hr_advance_edit`, `hr:advances/edit` + manage DataScope): full lifecycle advance editing including `advance_date` and net-delta Vault/GL adjustments.
- `POST /home/settings/hr/` (`hr_settings`, `section=leave_type_toggle`, `settings:hr/manage`): toggles `LeaveType.is_active`.

### 9.5 HR Shift & Meeting GPS Preview Endpoints
- `POST /hr/attendance/gps-preview/` (`hr_attendance_gps_preview`, `@require_permission('hr:attendance/checkin')`):
  - **Form Body**: `lat`, `lng`, `accuracy` (optional). Strictly evaluates against `request.user.employee_profile` (ignores arbitrary employee IDs) and enforces per-user rate limiting (`30 / 5 min`, HTTP `429` when exceeded).
  - **Response**: `{ "ok": true, "gps_required": true, "target_location_name": "...", "allowed_radius_m": 150, "current_distance_m": 350, "excess_distance_m": 200, "within_radius": false, "accuracy_m": 18.0, "accuracy_status": "ok", "eligible": false, "failure_code": "outside_radius", "status_message_ar": "...", "can_bypass_gps": false, "can_request_exception": true }`. Never exposes raw branch coordinates and coarsens distance reporting (integer meters `<= 1000m`, nearest `10m` beyond `1000m`). Informational only; `POST /hr/attendance/punch/<action>/` re-validates authoritatively on the server.
- `POST /hr/meetings/<pk>/gps-preview/` (`hr_meeting_gps_preview`, `@require_permission('hr:meetings/checkin')` + `meeting` view DataScope + invited `MeetingAttendance` verification + active/non-cancelled meeting guard + `30 / 5 min` per-user rate limit):
  - **Form Body**: `lat`, `lng`, `accuracy`. Same privacy-preserving JSON contract (`target_location_name`, `allowed_radius_m`, `current_distance_m`, `excess_distance_m`, `accuracy_status`, `eligible`, `can_bypass_gps`).
- `POST /hr/meetings/<pk>/checkin/` (`hr_meeting_checkin`, `@require_permission('hr:meetings/checkin')`):
  - Accepts `force_bypass=1` + `bypass_reason` strictly when the actor holds `hr:attendance/bypass_gps` (**unconditionally mandatory** non-empty `bypass_reason` per Decision 5 regardless of `HRSettings`, logged as `MEETING_GPS_BYPASSED`). JSON error responses include `gps_failure` and `can_bypass_gps` flags.

---

## 10. Unified Payroll/Payslip PDFs, Agreement PDF & Catalog Product Search API

### 10.1 Payroll & Payslip PDF Endpoints (`hr/views.py`)
- `GET /hr/payroll/<int:pk>/pdf/` (`hr_payroll_pdf`)
  - **Permission**: `@require_permission('hr:payroll/export')` + `payrollrun` view scope + `payrollentry` scoped queryset.
  - **Query Parameters**: `format=detailed|simple` (default `detailed`), `download=1` (attachment vs inline preview), `include_signatures=1|0`, `include_notes=1|0`, `include_company_info=1|0`.
  - **Response**: `application/pdf` (`X-Content-Type-Options: nosniff`), branded A4 ReportLab PDF (`PDF_GENERATED` audit log).
- `GET /hr/payroll/entry/<int:entry_id>/payslip/pdf/` (`hr_payroll_entry_payslip_pdf`)
  - **Permission**: Dual authorization — employee self-service (`hr:self_service/view`, own `approved`/`partially_paid`/`paid` entry only) OR HR/Finance (`hr:payroll/view` + object-level `view` DataScope).
  - **Query Parameters**: `download=1` (optional attachment), `include_signatures=1|0`, `include_notes=1|0`, `include_company_info=1|0`.
  - **Response**: `application/pdf` (`X-Content-Type-Options: nosniff`), Portrait A4 ReportLab PDF (`PDF_GENERATED` audit log).

### 10.2 Reusable Catalog Product Search API (`catalog/views.py`)
- `GET /catalog/api/search/?q=<text>&limit=<N>` (`catalog_products_search_api`)
  - **Permissions**: `@require_permission(['catalog:products/list', 'catalog:products/view', 'activities:agreements/create', 'activities:agreements/edit', 'activities:agreements/list', 'sales:orders/create', 'purchases:orders/create', 'inventory:memos/manage'])`.
  - **Behavior**: Arabic-normalized search (`filter_by_arabic_search`) across `name`, `sku_code`, `barcode`, `generic_name`, `category__name` strictly over `is_active=True` products. Never exposes `default_purchase_cost`.
  - **Response (`200 OK`)**:
    ```json
    {
      "results": [
        {"id": 10, "name": "بانادول إكسترا", "sku_code": "SKU-PAN-1", "unit": "علبة", "category_name": "أدوية عامة", "retail_price": "45.00", "text": "بانادول إكسترا (SKU-PAN-1)"}
      ],
      "count": 1
    }
    ```

### 10.3 Agreement v2 PDF & Settings Endpoints (`activities/views.py`, `master_data/views.py`)
- `GET /activities/agreements/<int:pk>/pdf/` (alias `/agreements/<int:pk>/pdf/`, `agreement_pdf`)
  - **Permission**: `@require_permission('activities:agreements/pdf')` + object-level `can_user_access_object(user, agreement, 'view')`.
  - **Query Parameters**: `download=1`, `include_signatures=1|0`, `include_company_info=1|0`.
  - **Response**: `application/pdf` (`X-Content-Type-Options: nosniff`), branded Portrait A4 ReportLab PDF with Q6 privacy-safe clients, product-quantity snapshot table, split-safe multiline `المدة والتفاصيل`, and `PDF_GENERATED` audit log.
- `GET /activities/agreements/` & `GET /activities/agreements/export/`: Support additional multi-select filters `position` (`AgreementPositionOption` IDs) and `product` (`Product` IDs) with full Excel export parity.
- **Agreement Settings (`/home/settings/agreements/`, `/settings/agreements/`, `settings:agreements/manage`)**:
  - `POST /home/settings/agreements/positions/add/` (`agreement_position_create`)
  - `POST /home/settings/agreements/positions/<pk>/edit/` (`agreement_position_edit`)
  - `POST /home/settings/agreements/positions/<pk>/toggle/` (`agreement_position_toggle`)
  - `POST /home/settings/agreements/positions/<pk>/delete/` (`agreement_position_delete`, `ProtectedError`-safe)
  - `POST /home/settings/agreements/fields/save/` (`agreement_fields_save`)

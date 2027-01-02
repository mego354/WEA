# UI & UX Guidelines

This document outlines the user interface specifications, front-end architecture, and interaction patterns for WEA Pharma ERP.

---

## 1. Core Design Philosophy

- **Product Owner UI Preference**: Strict preference for simple, clean, compact UI without verbose notes, paragraphs, or oversized components. Present data concisely using icons and simple text. Avoid full-page refreshes on drawer/filter operations.
- **Enterprise Density**: High information density suited for operational workflows, pharmaceutical sales representatives, and warehouse operators.
- **Arabic RTL Native**: First-class Right-to-Left layout (`dir="rtl"`, `lang="ar"`), using the modern **Cairo** typeface.
- **Brand Identity**: Primary teal brand color (`#27bebe` / `brand.500`), paired with neutral grays (`slate`/`zinc`) and semantic status tokens.

---

## 2. Color Palette & Semantic Tokens

| Token | Hex / Class | Usage |
|---|---|---|
| `brand-500` | `#27bebe` | Primary brand accent, primary CTA buttons, active navigation states. |
| `brand-600` | `#209e9e` | Button hover and active states. |
| `brand-50` | `#f0fbfb` | Active navigation highlights, subtle card accents. |
| `success` | `emerald-600` | Approved status, completed visits, stock additions, positive balances. |
| `warning` | `amber-500` | Pending approval, exception requested, distance warning, low stock. |
| `danger` | `rose-600` | Rejected, disapproved, out of stock, cancelled orders. |
| `neutral-surface` | `bg-white` / `bg-slate-50` | Table rows, card containers, dropdown menus. |

---

## 3. Responsive Navigation Architecture

```text
[ Desktop View (lg+) ]
┌───────────────────────────┬──────────────────────────────────────────┐
│ Main Content Area         │ Sticky Right Sidebar                     │
│ (Tables, KPI Cards, Forms)│ - Navigation links with Material Symbols │
│                           │ - User profile & quick branch switcher   │
└───────────────────────────┴──────────────────────────────────────────┘

[ Mobile View (< lg) ]
┌──────────────────────────────────────────────────────────────────────┐
│ Top Bar: Brand Logo + Area Selector + Hamburger Drawer Trigger       │
├──────────────────────────────────────────────────────────────────────┤
│ Scrollable Content Area                                              │
├──────────────────────────────────────────────────────────────────────┤
│ Bottom Navigation Bar: Home | Visits | Orders | Clients | Profile    │
│ Floating Action Button (FAB): Quick Creation Sheet                   │
└──────────────────────────────────────────────────────────────────────┘
```

1. **Desktop**: Fixed right sidebar with collapsible sections, top breadcrumbs, and user menu.
   - **Deterministic Active Navigation (`resolve_active_nav` + `initSidebarActiveState`)**: Server-side URL resolution in `master_data/templatetags/erp_tags.py` (`resolve_active_nav` mapping URL names across aliases plus ordered longest-prefix fallback) stamps `data-erp-active-link="1"` strictly on the matching route inside `#sidebar-nav-scroll` (preventing substring collisions such as `/settings/agreements/` vs `/agreements/` or `/settings/visits/templates/` vs `/visits/`). Client-side `initSidebarActiveState()` collapses all unrelated sections, highlights the active item (`bg-teal-50 text-[#27bebe] font-bold border-r-2 border-[#27bebe]`), expands ancestor submenus recursively (`rotate-180`), highlights parent category buttons, and centers the active link inside `#sidebar-nav-scroll` via `scrollSidebarActiveToCenter`.
   - **Accordion Focus**: Opening a menu section collapses unrelated sibling sections so the sidebar stays compact and focused.
   - **Eight Logical Settings Hubs (`#submenu-settings` + `templates/components/settings_hub_tabs.html`)**: Settings navigation is consolidated into 8 permission-aware hubs: (1) Users & Permissions (`users_list`, `roles_list`, `users_settings`), (2) Visits & Field Operations (`visit_templates_list`, `location_settings`, `agreements_settings`), (3) Areas & Bricks (`areas_settings`), (4) Company & Operations (`branding_settings`, `sales_settings`, `purchase_settings`, `inventory_settings`, `contact_classifications_settings`), (5) Reports & Groups (`reports_settings`, `report_groups_settings`), (6) HR Settings (`hr_settings_hub`), (7) Accounting Settings (`accounting_settings` with `general` and `categories` tabs + `accounting_expense_type_create`/`accounting_expense_type_edit`), and (8) System & Audit (`audit_logs_list` strictly SuperAdmin-gated, `r2_storage_settings`). Each hub entry link resolves dynamically to the first sub-page the current user is permitted to access, and grouped hubs render a mobile-first scrollable RTL tab bar (`min-h-[40px]` touch targets). Retired dead settings pages (`/settings/expenses/`, `/settings/tickets/`, `/settings/requests/`) are excluded from navigation and redirect safely.
2. **Mobile**:
   - Slide-over drawer for secondary links and settings (re-runs `initSidebarActiveState()` and auto-centers the active item in `#sidebar-nav-scroll` on open).
   - Fixed bottom navigation bar for high-frequency actions (Home, Visits, Orders, Clients, Profile) aligned with `active_nav`.
   - Bottom-right Floating Action Button (FAB) triggering a bottom sheet for rapid creation (New Visit, New Order, New Client).
   - **Mobile Topbar Refresh Button**: Fixed in the header (`lg:hidden min-w-[44px] min-h-[44px]`) next to notifications for instant page reloading on mobile touch devices.

---

## 4. Drawers & Filter Preservation

### Client Filter Drawer & Shared Area/Brick Multiselect
- **Centralized Global Loader (`window.ERPLoader`)**: Renders a centered full-viewport spinner overlay covering underlying content during full-page navigations and async fetch/filter/bulk operations, with `try/finally` error cleanup and bfcache `pageshow` recovery. Fast keystroke typeaheads opt out via `X-Skip-Global-Loader`.
- **Shared Area/Brick Multiselect (`area_brick_multiselect.html` / `area_brick_multiselect.js`)**: Shared across Bulk Planned Visits, Dedicated Edit Plan & Copy Plan pages (`_plan_customers_filter_bar.html` backed by plan-scoped `search-areas` / `search-bricks` APIs so autocomplete never exposes out-of-plan or out-of-scope options), Visits List, Agreements List, Sales Orders List, and Contacts List. Opens immediately on focus/click to display authorized options, caches responses in memory with `AbortController` cancellation, preserves multi-selection chips, and clears orphaned bricks when a parent area is removed.
- **Shared Generic Choice Multiselect (`templates/components/choice_multiselect.html` / `static/js/choice_multiselect.js` & thin wrapper `account_type_multiselect.html`)**: Unified United UI multi-select dropdown supporting visible checkboxes, Arabic-normalized local search (`matchesNormalizedArabic`), optional remote AJAX search (`search_url` with 220ms debounce + `AbortController` + `setExtraParams` for dependent filtering), `Select All` (local lists only; omitted on unbounded remote datasets), `Clear All`, selected-count badge, individual removable chips, keyboard navigation, single delegated outside-click/Escape listener, and idempotent `data-choice-ms-initialized` initialization. Legacy `static/js/account_type_multiselect.js` has been retired.
- **Reusable ECharts Lifecycle Helper (`static/js/erp_charts.js` / `window.ERPCharts.mount`)**: Shared responsive chart lifecycle manager (`ResizeObserver`, `document.fonts.ready`, container reflow handling, `onClick` binding, clean disposal) used on Finance Dashboard (`#finCashflowChart`, `#finExpenseCatChart`), Home Dashboard sunburst charts, and Performance Overview. Mobile pie/donut charts use `touch-action: pan-y`, `tooltip.confine: true`, and an accessible scrollable Arabic HTML legend so vertical page scrolling is never hijacked and long category names never clip.
- **Standardized Backend Filter Parsing (`master_data/filter_utils.py`) & Chip Removal (`url_remove_param`, `make_choice_options`)**: `parse_multi_int`, `parse_multi_str`, `parse_single_int`, `resolve_scoped_area_brick_filters`, `resolve_scoped_creator_filter`, `resolve_scoped_responsible_filter`, and `scope_customers_for_responsible_users` accept single, repeated, comma-separated, and bracketed (`[]`) query formats, enforce fail-closed `ScopeResolutionService` validation, and power multi-select filters across the application (with dependent AJAX customer filtering via `ERPChoiceMultiselectInstances.<id>.setExtraParams(...)` on Sales pages). `url_remove_param` removes individual values from repeated, comma-separated, and `[]` params while clearing companion date presets and alias keys; `area_brick_multiselect` includes dedicated `Clear All` actions.
- **Display All & Select All Results**: Supports loading all matching clients in one action (`show_all=1`), selecting all matching filtered results across pages (`action=select_all_ids`), and filtering by `contact_status` (`Customer` / `Lead`) inside the `/planned-visits/` drawer with clear full-selection vs individual-count indicators.
- **State & Selection Persistence across Reload**:
  - Drawer open/closed state (`wea_planned_drawer_open`), selected contact IDs (`wea_planned_selected_ids`), and scheduled date (`wea_planned_bulk_date`) are persisted in `sessionStorage`.
  - Upon successful plan submission, cached session storage entries are cleanly purged.
- **Pagination (`smart_page_range`)**: Compact pagination showing current, neighbor, first, last, and `'...'` ellipsis.
- **List Statistics Cards**: Always computed from the active filtered, scoped queryset on every list page (`contacts`, `visits`, `agreements`, `sales`, `purchases`, `inventory`, `treasury`, `catalog`, `accounts`). On `/visits/`, the Planned (`plan_type=planned`), Unplanned (`plan_type=unplanned`), Approved (`approval_status=approved`), and Pending (`approval_status=pending`) statistics use `{% url_replace ... page=1 %}` links with active-state highlights, preserving all active filters and DataScope.

---

## 5. Table Standards & Column Customization

1. **Column Manager (`table_column_manager.js`)**:
   - Interactive column visibility picker (`#col-picker-dropdown` via `templates/components/table_column_picker.html`) enabled across all operational list views, reports, and performance tables.
   - Desktop/tablet renders icon + `"الأعمدة"` label; mobile renders compact icon-only button with RTL viewport-collision flipping (`left`/`right` auto-flip) to prevent clipping.
   - Required columns support both `data-required="true"` and `data-col-required="true"`; column visibility toggles use inline `style.display='none'` so responsive Tailwind classes are preserved.
   - Preferences saved in browser `localStorage` keyed by table ID / route.
2. **List Smart Search (`static/js/list_smart_search.js`)**:
   - Automatically attaches debounced (`220ms`) scoped suggestions via `GET /api/list-suggestions/?module=<module>&q=<query>` to any list search `<input data-smart-search-module="...">`.
3. **Excel Exports (`master_data/excel_utils.py`)**:
   - Unified `.xlsx` exports include dynamic `CompanyProfile` branding headers (company name, contact info, report title, export timestamp/user) and respect active list filters and user data scope.
2. **Horizontal Scrolling & Pinning**:
   - Tables wrap in `overflow-x-auto`.
   - First column (checkbox/ID) and trailing action column (buttons) can be pinned with sticky positioning.
   - Cells use `whitespace-nowrap` with compact vertical padding (`py-2.5 px-3`).

---

## 6. Forms & Inline Modals

- **Unified Deletion Confirmation Modal (`confirm_delete_modal.html`)**:
  - Global reusable confirmation popup modeled after the Catalog Categories standard.
  - Replaces **all** native browser `confirm(...)` and `alert(...)` dialogs across the entire application (0 native dialogs remain).
  - Supports both POST form submission (`formAction` / `formEl`) and custom JS callbacks (`onConfirm`) for AJAX/bulk actions (e.g., Plan Edit, Plan Copy, HR Targets, Settlements, Settings).
  - Displays red warning icon, item identifier, irreversible action warning, optional related-records alert, and double-submit protection.
  - Supports non-destructive reversals (e.g. treasury reversals, purchase cancellations) with customizable button colors and icons via `showConfirmDeleteModal({ ... })`.
- **Context-Preserving Modals**: Quick actions (e.g. Start Visit GPS Check-In Modal, Distance Exception Reason, Void Order) open compact centered modals without navigating away from the list or detail view.
- **Client-First Template Cascading**: In visit forms, selecting the client automatically queries eligible templates via AJAX, preventing selection of incompatible templates.
- **Territorial Cascading Dropdowns**: Selecting a Governorate dynamically updates the Brick/Subarea selector with child areas.
- **Submit Button State Management & bfcache Recovery**: Form submit buttons automatically disable (`data-erp-auto-disabled="1"`) and display a loading spinner upon submission to prevent accidental duplicate requests, and automatically re-enable on browser back/forward `pageshow` events so bfcache never leaves controls stuck disabled.
- **Textarea & LTR Input Helpers**: `textarea.mat-like-control` uses `height: auto; min-height: 76px;` so multi-line notes never clip inside the fixed 36px single-line height, and `.dir-ltr` standardizes left-to-right alignment for phone numbers, emails, IBANs, codes, usernames, and numeric inputs.
- **Reusable Smart Search Combobox (`static/js/smart_select.js` / `window.ERPSmartSelect`)**:
  - Automatically enhances `<select data-smart-select="true">` across Sales, Purchases, and Treasury create/edit forms, list filter bars/drawers, and modals.
  - Supports instant client-side Arabic-normalized filtering (`window.normalizeArabicSearch`, `window.matchesNormalizedArabic`: `أ/إ/آ/ا`, `ة/ه`, `ى/ي`, diacritics stripped, collapsed spaces) and optional debounced (`220ms`) remote endpoint lookups (`data-search-url`) with `AbortController`, in-memory query cache, and `X-Skip-Global-Loader: 1`.
  - Preserves native `<select>` `name`, `value`, `required` validation (without focusability errors), `change` events (including filter auto-submit and cascading order dropdowns via `MutationObserver` and `window.ERPSmartSelect.refresh(...)`), keyboard navigation (`ArrowDown`/`ArrowUp`/`Enter`/`Escape`), and viewport collision flipping for desktop and mobile RTL screens.


- **Unified Viewport-Safe Row Action Menu (`static/js/row_action_menu.js`, `templates/components/row_action_menu.html`)**:
  - Replaces inline multi-button clusters and native `confirm(...)` dialogs in list tables with a fixed-position (`z-[110]`) RTL `more_vert` dropdown portal so menus are never clipped inside `overflow-x-auto` tables. Applies `preventScroll: true` focus, a 150ms post-open scroll grace guard so mobile/touch scroll jitter never dismisses freshly opened menus, and layers `#global-confirm-delete-modal` at `z-[120]` above the portal.
- **Unified Questionnaire Renderer (`templates/activities/_questionnaire_field.html`)**:
  - Shared mobile/desktop partial rendering all template question types—including searchable `suggested_products` widgets with count badges and `<question>_present` empty-submit markers—uniformly across template preview, active visit completion, and the finished-visit Edit Answers modal.
- **Unified Detail Page Action Menu (`templates/components/detail_action_menu.html`)**:
  - Keeps primary workflow state-transition buttons visible in detail headers while grouping secondary actions (PDF export, print, edit, cancel, delete) inside a `more_vert` dropdown.
- **Unified Transaction Attachments (`attachments_uploader.html`, `attachments_gallery.html`, `attachments_modal.html`, `static/js/attachment_uploader.js`)**:
  - Supports multi-file image/PDF uploads on create/edit forms (including Accounting `expense_create.html`), inline galleries on detail pages, and a shared modal (`openAttachmentsModal`) for list-only records (`Collection`, `VendorPayment`, `VaultTransaction`, `ExpenseVoucher`).
  - **In-Browser WebRTC Camera Capture (`templates/components/camera_capture_modal.html`, `static/js/attachment_uploader.js`)**: Every existing business upload input (`attachments_uploader.html`, `attachments_gallery.html`, `attachments_modal.html`, `contact_detail.html`, `product_form.html`, `branding_settings.html`; excluding `.xlsx` Excel import) preserves the primary `<input type="file">` without `capture` (`اختيار ملف / معرض`) alongside a dedicated `التقاط بالكاميرا` trigger that opens a global in-page live camera modal using `navigator.mediaDevices.getUserMedia()` (preferring rear camera `facingMode: { ideal: 'environment' }` with automatic fallback to `{ video: true }` for desktop webcams, camera-switch toggle, and hardware Flash/Torch toggle via `track.applyConstraints({ advanced: [{ torch }] })` when supported by the device). Users see live preview → capture → still preview → retake or confirm; on confirmation, the frame is encoded to a JPEG `File` (`camera_YYYYMMDD_HHMMSS.jpg`), attached to the host form's file input via `DataTransfer` (accumulating multiple sequential captures + PDFs on multi-file forms, auto-submitting on detail galleries, or updating live previews on product/branding forms), and all `MediaStream` tracks are stopped immediately on confirm, cancel, close, `Escape`, error, `visibilitychange`, `pagehide`, or `beforeunload`. Works directly in HTTPS and `localhost` browsers without requiring any Capacitor APK/IPA update; hidden `capture="environment"` inputs remain as a fallback when `getUserMedia` is unavailable or blocked. `master_data/media_service.py` applies `ImageOps.exif_transpose` so portrait photos never save rotated.
  - **Troubleshooting & External Capacitor Wrapper**: Plain HTTP (non-localhost) blocks `getUserMedia` by browser security policy — always use HTTPS in production. If camera permission is denied, allow Camera in the browser site settings (lock icon) and retry, or click `استخدام منتقي الجهاز`. Inside the external Capacitor mobile wrapper, native camera access additionally requires `android.permission.CAMERA` + `FileProvider` + `WebChromeClient.onShowFileChooser` (Android) and `NSCameraUsageDescription` + `NSPhotoLibraryUsageDescription` (iOS) in the external mobile build.
- **Standardized Contacts-Style Filter Drawer Toggle (`templates/components/filter_drawer_toggle.html`, `.erp-filter-drawer`, `toggleErpFilterDrawer`)**:
  - All operational list pages use the compact `filter_list` drawer toggle button with a top-right circular active-filter count badge (`data-filter-badge`) and a left-docked slide-out `.erp-filter-drawer` (`320px`, `max-w-[92vw]`) featuring a `"فلتر"` header badge, `arrow_forward` close button, backdrop click dismissal, and `Escape` key handler.
- **Unified Compact Date Range Filter (`templates/components/date_range_filter.html`, `static/js/date_range_filter.js`, `master_data/date_filter_utils.py`)**:
  - Placed inside the standardized Filter Drawer (or report filter bar) with a collapsible summary header (`data-drf-toggle`) and quick preset pills (`all_time`, `today`, `yesterday`, `last_7_days`, `last_30_days`, `this_month`, `last_month`, `quarter`, `this_year`/`year`, `custom`).
  - Vertical `من تاريخ` and `إلى تاريخ` date inputs (`data-drf-custom-box`) are revealed **only** when `فترة مخصصة` (`custom`) is selected, preventing horizontal overflow and unexpected form auto-submission inside drawers.
  - Transactional list pages default to `all_time`; Reports, Performance views, and `/home/` default to `this_month`.
- **Unified Responsive Tables Across Desktop & Mobile**:
  - All list views that render tables (`sales`, `purchases`, `sales_returns`, `purchase_returns`, `visits`, `contacts` table mode, `audit_logs`, accounting ledgers, inventory, treasury, and financial/analytical reports) remain scrollable `overflow-x-auto` tables on mobile (`< 768px`) with the exact same columns, information, column visibility picker (`table_column_manager.js`), and viewport-safe `more_vert` (`openRowActionMenu`) actions — never swapping to truncated mobile-only card layouts (`view=cards` is removed from `visits`) or hiding columns via `hidden md:table-cell`.
- **Global Non-Blocking RTL Toast Stack (`templates/components/toast_container.html`, `window.ERPToast`)**:
  - Replaces native blocking browser `alert(...)` calls with accessible RTL toast notifications (`ERPToast.error`, `ERPToast.warning`, `ERPToast.success`, `ERPToast.info`).
- **Arabic Terminology & Currency Standardization**:
  - Clean Arabic page titles and headings without redundant English parentheticals or duplicate `- WEA Pharma ERP` / `- Bricks Rep` suffixes (`base.html` appends `- WEA Pharma ERP` centrally).
  - Currency is standardized to `ج.م` across all views, cards, tables, charts, and print templates. Standard technical abbreviations (`PDF`, `Excel`, `SKU`, `GPS`, `R2`) are preserved.
- **Bottom-Only Form Primary Submit Actions**:
  - Create/edit forms and active visit completion forms (`visit_detail.html`) place primary submit actions at the bottom below all questions and fields across desktop, tablet, and mobile (with `save_draft` and unanswered-question client-side notices removed).
- **Inventory Memo Form Consistency (`templates/inventory/memo_create.html`)**:
  - Uses the unified white `ملخص الإجماليات` breakdown card, responsive desktop-table / mobile-card item rows with `md:hidden` mobile cost fields, generous column widths (`min-w-[260px]` product, `min-w-[145px]` expiry date), and read-only stock-cost display for outward memos.
- **Configurable PDF Invoices, Collections & Account Statements (`templates/components/pdf_export_modal.html`, `master_data/pdf_core.py`, `master_data/pdf_service.py`)**:
  - Unified A4 RTL ReportLab PDF visual architecture (`12mm/12mm/17mm` margins, bundled `DejaVuSans` Arabic TTF fonts, Pillow-normalized `CompanyProfile` logo, margin-aligned `صفحة X من Y` footer) powering invoices, returns, statements, composable reports, performance overview, financial dashboard, and both single-record & filtered-list Collection Statement PDFs (`#collectionPdfModal`, Simplified/Detailed + Preview/Download).
  - Active HTML browser-print views (`sales_order_print.html`, `payroll_payslip.html`) share `templates/components/print_document_header.html`.


## Redesigned Reports Hub, Runner, Overview Export & Settings UI

- **Navigation**: Sidebar consolidates Performance & Reports under a single top-level entry (`الأداء والتقارير` → `/reports/`, falling back to `/performance/overview/` when the user only holds `performance:overview/view`). All `/performance/*` URLs remain active and highlight `الأداء والتقارير`. Hub 5 in Settings links to the 2-tab Reports Settings Hub (`تعريفات التقارير` `/settings/reports/` | `مجموعات أنواع الحسابات` `/settings/report-groups/`).
- **Performance Overview Export Sheet & Unsuccessful Visits Drill-Down**: Desktop modal / mobile bottom sheet (`rounded-t-3xl`, sticky footer) with `Excel` / `PDF` toggle, section checkboxes (including `visit_details` and `unsuccessful_visits` by default), Coverage List subset selector (`الكل` / `المزارة فقط` / `غير المزارة`), and tappable Account Group checkboxes with live counts. Clicking KPI card `المنتهية غير الناجحة` opens the dedicated 4th drill-down tab backed by `/performance/overview/unsuccessful-visits-api/`.
- **Dynamic Report Runner (`templates/reports/report_runner.html`)**: Collapsible mobile filter card (without dropdown-clipping `overflow-hidden`) supporting multiselect Representative filtering (`choice_multiselect.html`), clear required-input prompt, clickable visit/contact links, one-click PDF/Excel exports forwarding active filters, and responsive section cards.
- **Per-Address Contact GPS & Quick Add Modal (`templates/contacts/contact_create.html`, `contact_edit.html`, `contact_detail.html`)**: Each address card embeds a compact GPS strip backed by one shared responsive modal reusing `templates/components/location_picker.html` (`window.ERPLocationPickers[pid]`). Contact Detail adds a permission-gated (`can_edit_contact`) `إضافة عنوان` modal with scoped Governorates/Bricks (`contact_subareas_api`) and Leaflet GPS picker (`contact_detail_add_addr_gps`).
- **Global Multiselect Scripts & Mobile Drawer Polish**: `choice_multiselect.js` and `area_brick_multiselect.js` are loaded once in `templates/layouts/base.html`. `.no-scrollbar`, filter drawer body scroll locking, safe-area inset padding on drawers/sticky bars, and non-blocking mobile numeric cost inputs in `memo_create.html` ensure reliable mobile operation.


## Smart-Select Lifecycle, Shared Order Math & Unlocalized Numeric Inputs

- **`window.ERPSmartSelect` (`static/js/smart_select.js`)**:
  - Reads live empty `<option value="">` text on `syncFromSelect()`, mirrors `.has-error` / `border-rose-500` / `aria-invalid` onto `.erp-smart-select-trigger`, stops `Escape` propagation when closing an open dropdown inside a modal, and exposes `ERPSmartSelect.destroy(selectEl)` and `ERPSmartSelect.destroyAll(container)` for dynamic card cleanup.
- **Single-Select Contact Address Area/Brick (`static/js/contact_address_area_brick.js`)**:
  - Contact Create, Edit, and Detail Add/Edit Address modals all bind Area/Brick `<select data-smart-select="true">` pairs via `ERPContactAddressHelper.bindAreaBrickPair(...)` (Contacts list filters remain multiselect).
  - Multi-card address forms pair each `.subarea-select` with a synced hidden `<input type="hidden" name="address_brick[]" class="erp-address-brick-hidden">` so disabled Brick selects never shift POST array indices across cards.
  - Contact Create uses an HTML card builder (never `cloneNode`) and targets `activeCreateGpsCard` on `erp:location-selected`.
- **Unlocalized Financial Inputs & `static/js/order_form_calc.js`**:
  - Under `LANGUAGE_CODE = 'ar'`, never render localized comma decimals into `<input type="number">`, `data-*` numeric attributes, or JS literals; always use `|unlocalize` or `|stringformat:'.2f'`.
  - Shared client-side preview calculations use `window.ERPOrderCalc` (`round2`, `parseNum`, `calcLine`, `calcOrderTotals`, `formatMoney`).
- **Visit Detail Customer Navigation**: Customer name in the header and customer card renders as a same-tab link to `contact_detail` iff `can_view_contact`; the Start Visit GPS modal keeps the customer name as plain text.
- **Finance Dashboard Stats Toggle & Expenses Naming (v6.4)**: `/finance/dashboard/` wraps Row 1 + Row 2 KPIs in `#fin-stats-panel` (visible by default) with a header toggle (`إخفاء الإحصائيات` / `إظهار الإحصائيات`) persisted in `localStorage['wea_fin_dashboard_stats_v1']` (restored inline with zero layout shift and safe `try/catch`). `/finance/expenses/` sidebar and page UI use the clean label `المصروفات`.
- **Employee Documents Modal & Global Mobile Date/Time Inputs (v6.4)**: Employee document uploads on `/hr/employees/<pk>/` open in `#addEmployeeDocumentModal` (`z-50`) via `إضافة مستند`, with optional `العنوان (اختياري)` and `ملاحظات (اختياري)`, reusing `data-erp-uploader="1"` + global `#erp-camera-modal` (`z-[95]`) and `Escape`-key coordination so closing the camera never closes the parent modal. `templates/layouts/base.html` defines centralized mobile-safe styling for `input[type="date"]`, `input[type="time"]`, and `input[type="month"]` (`min-width: 0`, `appearance: none`, `min-height: 40px`, right-aligned `-webkit-date-and-time-value`, and `16px` font-size on `< 640px` viewports) alongside `dir="ltr"` and `grid-cols-1 sm:grid-cols-2` layouts across HR and Finance templates.
- **HR Lifecycle Action Parity, `بدل` Color Semantics & Branding Default Branch UI**:
  - **Destructive / Financial Actions**: All delete, archive, cancel, and reverse actions across HR (documents, future schedules, leaves, manual attendance, unused meetings, pending/disbursed advances, adjustments, target rules, incentive awards, draft payroll runs/entries, and HR settings/org structure) use `showConfirmDeleteModal()` or dedicated reason-capturing modals (mandatory reason for financial reversals and attendance deletion) with zero native browser `confirm()`/`alert()`. Desktop tables and mobile cards expose identical lifecycle actions.
  - **`بدل` Visual Semantics**: Consistent 3-way color coding across `/hr/adjustments/`, employee financials tab, payroll detail (Column E breakdown sub-line), and payslip: `مكافأة` (emerald green `+`), `بدل` (sky blue `+`), `جزاء / خصم` (rose red `-`).
  - **Branding Default Branch Section (`/home/settings/branding/`)**: Inline **"موقع الفرع الافتراضي"** card reuses `templates/components/location_picker.html` (zero duplicate map implementations), provides a Google Maps URL coordinate extraction helper + outbound link, shows active assigned employee count for the selected branch, dynamically syncs fields when switching branches, and preserves submitted values on HTTP `400` validation errors.


---

## Centralized Breadcrumb System (`master_data/breadcrumbs.py` & `templates/components/breadcrumbs.html`)

- All 128 authenticated ERP templates extending `templates/layouts/base.html` share a single semantic `<nav aria-label="breadcrumb">` component rendered automatically in the sticky topbar via `{% include 'components/breadcrumbs.html' %}` and `{% resolve_breadcrumbs %}`.
- **Visual standard**: Home icon (`home`), single RTL/LTR-aware chevron (`chevron_left` with `rtl:rotate-0 ltr:rotate-180`), standardized link style (`text-slate-500 hover:text-brand-600`), and `aria-current="page"` bold current title (`font-bold text-slate-800`).
- **Mobile (375px)**: Intermediate levels collapse with `hidden sm:inline-flex` while keeping Home, immediate parent, and current page visible and truncated with zero horizontal overflow.
- **Permission safety**: Parent links are rendered as `<a>` only when the current user passes `has_perm_or_admin` for that route; otherwise they render as plain text.
- **Excluded layouts**: Login (`accounts/login.html`), Django Admin (`admin/*`), Print/PDF (`*_print.html`), and component/AJAX partials.

---

## Shift & Meeting Attendance UX & Live GPS Widget

- **Shared GPS Status Widget (`templates/hr/_attendance_gps_status_widget.html`, `static/js/hr_attendance_gps.js`)**: Reusable mobile-first 2×2 metric strip (Required Location, Allowed Radius, Current Distance, Excess Distance / GPS Accuracy) backed by server-side `gps-preview` POST endpoints with a `تحديث الموقع` retry button and clear Arabic permission-denied recovery instructions.
- **Always-Discoverable Attendance States**: `meeting_detail.html` always renders `#attendance-card` with clear status pills, exact window opening time for prescheduled meetings, double-click locked submit button, authorized GPS bypass box, and reason-capturing cancel modal (`#cancelMeetingModal`). `meetings_list.html` surfaces per-card status badges and direct attend CTAs; `attendance_list.html` surfaces today's invited meetings strip, overnight shift badges, prominent rejected-exception banners (`manager_reason`, reviewer, `مرفوض` tab); `employee_detail.html` displays shift rejection and meeting override reasons plus own-profile quick shortcuts; `base.html` places `الاجتماعات` directly beneath `الحضور والانصراف`.

---

## Dynamic Company Branding, Previous Visit Overview & Collection PDF UX

- **Shared Company Brand Logo (`templates/components/company_brand_logo.html`)**: Renders `company_logo_url` (`object-contain` on a clean neutral surface supporting transparent PNG/WEBP) with automatic `onerror` fallback to `company_monogram` across desktop sidebar (`variant='sidebar'`), mobile drawer, mobile sticky topbar (`variant='topbar'`, `lg:hidden`, 375px-safe alongside hamburger & breadcrumbs), login page (`variant='login'`), and browser `<link rel="icon">`.
- **Previous Visit Overview Card (`templates/components/previous_visit_card.html`) & Shared Q&A Modal (`templates/components/visit_answers_modal.html`)**:
  - Displayed across all 3 visit-start entry points (`visit_form.html`, `visit_detail.html` inside `#start-visit-modal`, and `agenda.html` inside `#agenda-start-modal`) with non-blocking `AbortController` + per-contact cache and `X-Skip-Global-Loader: 1`.
  - Shows previous visit serial, date, Arabic outcome badge (`زيارة ناجحة` emerald / `زيارة غير ناجحة` rose / `مكتملة` slate), template, rep, notes excerpt, and a mobile-friendly button (`min-h-[36px]`) opening `#visit-answers-modal`.
  - **Modal Layering & XSS Safety**: `#visit-answers-modal` uses `z-[70]` (above `z-50` start modals, below `z-[120]` confirmation modal), renders all dynamic Q&A via DOM `createElement` + `textContent` (zero raw HTML interpolation), displays `لا توجد إجابات مسجلة في استبيان هذه الزيارة.` when empty, and intercepts `Escape` in capture phase so closing the Q&A modal never closes the underlying start modal or wipes GPS coordinates.
- **Collection Statement PDF Modal (`#collectionPdfModal` in `templates/components/pdf_export_modal.html`)**: Reused by both `/sales/collections/` toolbar (`طباعة PDF`, preserving full active `window.location.search` filters) and each row's `more_vert` action menu (`طباعة بيان التحصيل PDF`) with Simplified/Detailed toggle, optional customer-balance toggle (only when `sales:customers/accounting` is granted), and Preview/Download controls.
- **Unified HTML Print Header (`templates/components/print_document_header.html`)**: Standardized A4 `12mm` print header with `company_logo_url`, legal registration metadata, document badge, and footer bar reused across `sales_order_print.html` and `payroll_payslip.html`.

---

## Unified Treasury Transactions Hub & HR Payroll Remaining / Posted Editing UX

- **Treasury Vault Transactions (`/treasury/vault-transactions/` & `/treasury/vaults/<pk>/`)**:
  - Adds a `المصدر / المرجع` column showing color-coded source category badges and permission-safe parent links (`عرض الأصل`), plus a `source_category` multi-select filter in the filter drawer (with hidden multi-value preservation on the top search form and Excel export parity).
  - Replaces the unconditional Reverse button with the shared viewport-safe `more_vert` row action menu (`openRowActionMenu`), exposing only authorized & financially valid actions (`عرض الأصل`, `تعديل`, `عكس العملية`, `حذف السند`, `المرفقات`).
  - Reason-capturing `#vaultTxActionModal` renders exact Arabic financial-impact warnings before executing any reversal or delegated deletion; `#manualTxEditModal` and `#transferEditModal` handle standalone manual and paired transfer edits via reverse-and-repost.
- **HR Payroll Listing & Detail (`/hr/payroll/`, `/hr/payroll/<ID>/`, `employee_detail.html`)**:
  - `/hr/payroll/` displays 4 responsive top KPI cards (`عدد الكشوف`, `إجمالي صافي الرواتب`, `إجمالي المنصرف`, `إجمالي المتبقي للصرف` with explicit `معتمد مستحق` vs `مسودات` breakdown) aggregated over the full filtered, scoped queryset plus a `المتبقي` table column.
  - `/hr/payroll/<ID>/` displays 5 responsive top KPI cards (adding `إجمالي المنصرف` and `إجمالي المتبقي للصرف`), adds `المتبقي` right after `المصروف`, keeps `<title>` clean (single `#payrollDeleteModal`), and enables the `تعديل` button on eligible posted/paid rows (`hr:payroll/edit_posted`).
  - Reuses the single `#payrollEditModal` for both draft and posted/paid rows: in posted mode it surfaces live `صافي المستحق`, `المنصرف سابقاً`, `المتبقي قبل/بعد التعديل`, mandatory `سبب التعديل`, and an inline rose overpayment warning with a Payslip link whenever live `new_net < paid_amount`. `employee_detail.html` (`?tab=financials`) displays `المنصرف` and `المتبقي` on both desktop tables and mobile cards.

---

## Unified Payroll/Payslip PDFs, Global Print Shell & Agreements v2 UX

- **Global Browser Print Shell (`templates/layouts/base.html`)**: Defensively applies `print:hidden` to `#global-top-progress`, `#global-page-loader`, `#sidebar-overlay`, `#sidebar`, top `<header>`, flash messages, and mobile bottom `<nav>`, plus `print:mr-0` and `print:p-0 print:pb-0` on the content shell so accidental browser printing (`Ctrl+P`) never prints navigation chrome.
- **Reusable PDF Export Modals (`templates/components/pdf_export_modal.html`)**: Adds `#payrollPdfModal` (`openPayrollPdfModal` — Detailed Landscape / Simple Portrait toggle + signatures/notes/company options + Preview/Download) and `#agreementPdfModal` (`openAgreementPdfModal` — signatures/company options + Preview/Download). `payroll_payslip.html` replaces raw `window.print()` with direct **معاينة / طباعة PDF** and **تحميل PDF** buttons; `payroll_list.html`, `payroll_detail.html`, and `employee_detail.html` expose permission-gated PDF actions.
- **Agreements v2 Dynamic Form & Settings (`templates/activities/agreement_form.html`, `templates/settings/agreements_settings.html`)**:
  - Dynamically renders enabled fields with admin-configured labels, help text, and required badges from `AgreementFieldSetting`.
  - Reuses `templates/components/choice_multiselect.html` (with live remote AJAX search via `/contacts/api/search/` and `/catalog/api/search/`) for both **العملاء المرتبطون** and **المنتجات والكميات**, automatically synchronizing a responsive mobile-friendly per-product whole-number quantity list (`min="1" step="1"`, preserving existing quantities when products are added/removed).
  - `/agreements/` retires the divergent inline create modal in favor of the canonical full-page form, adds `موقف الاتفاقية` and `المنتجات` columns/filters + `+N` multi-client indicator + `طباعة PDF` in the row action menu; `/agreements/<pk>/` displays Q6 privacy-safe clients, product-quantity snapshot cards/table, and `#agreementPdfModal` trigger.
  - `/settings/agreements/` organizes configuration into 3 clean tabs: `أنواع الاتفاقيات` (`types`), `موقف الاتفاقية` (`positions`), and `حقول الاتفاقية` (`fields`).

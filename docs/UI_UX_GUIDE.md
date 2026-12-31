# UI / UX & Frontend Architecture Guide

## 1. Zero-CDN Self-Hosted Asset Pipeline

Production deployments load **zero third-party runtime CDNs** (full offline / intranet / strict-CSP compatibility):

- **Tailwind CSS:** Compiled locally via `npm run build:css` (`static/css/src/app.css` → `static/css/app.min.css`, committed and served via Django staticfiles / Nginx). Always rebuild `app.min.css` whenever adding new Tailwind utility classes to templates.
- **Typography & Icons:** Self-hosted Arabic Cairo font (`static/fonts/`) and Material Symbols (`static/vendor/`).
- **Maps & Charts:** Bundled Leaflet (`static/vendor/leaflet/`) and ECharts (`static/vendor/echarts/`) loaded from `{% static %}`.
- **PDF Typography:** Bundled Cairo Regular & Bold TTF fonts (`static/fonts/Cairo-Regular.ttf`, `Cairo-Bold.ttf`) for crisp Arabic RTL ReportLab invoices and statements.

---

## 2. Dynamic White-Label Theme Tokens

`master_data/context_processors.py::company_context` injects `company`, `brand_palette`, `brand_initials`, `currency_symbol`, `currency_code`, and `enabled_modules` into every template.

- `:root` exposes `--brand-primary` and `--brand-50` .. `--brand-900` derived dynamically from `CompanyProfile.primary_color` (`#RRGGBB`).
- Use `bg-brand-600`, `text-brand-700`, `border-brand-500`, `ring-brand-500`, etc. — **never** hardcode raw brand hex colors in templates or CSS.
- Browser storage keys use neutral `erp_*` prefixes.

---

## 3. Currency, Localization & Number Formatting

- **Centralized Arabic Locale (`config/formats/ar/formats.py`):** Configured via `FORMAT_MODULE_PATH = ['config.formats']` with `USE_THOUSAND_SEPARATOR = False` so numbers consistently use dot decimals (`.`) and comma thousands (`,`), and dates consistently render as `dd/mm/yyyy` (`d/m/Y` / `d/m/Y H:i`) across all Arabic RTL templates.
- **Template Filters & Tags (`master_data/templatetags/erp_tags.py`):**
  - `{{ amount|money }}` renders formatted money with `company.currency_symbol` (`master_data/formatting.py`).
  - `{{ val|num }}`, `{{ dt|erp_date }}`, and `{{ ts|erp_datetime }}` format numeric and temporal values consistently.
  - `{{ currency_symbol }}` renders the active company currency symbol in table headers and form labels.
  - Never hardcode currency strings (`ج.م` / `EGP`) in templates, services, notifications, PDFs, or Excel sheets.
- **Arabic RTL Numeric Inputs:** Always apply `|unlocalize` to numeric `<input type="number" value="{{ val|unlocalize }}">` fields with `dir="ltr"` and parse server-side via `master_data.validation_utils.parse_decimal_input()` so Arabic/Eastern digits and locale separators never fail validation.

---

## 4. Interaction, Modals, Print Hygiene & Navigation Standards

- **Zero Native Browser Dialogs:** Never use `window.alert()`, `window.confirm()`, or `window.prompt()`. Use the shared `showConfirmDeleteModal(...)` or dedicated Tailwind modal dialogs (`role="dialog" aria-modal="true"`).
- **Compact High-Density RTL Layout & Clean Printing:** Tables use clean horizontal scroll wrappers (`overflow-x-auto`), tabular monospace numbers (`font-mono` + `dir="ltr"`), and deficit styling (`text-rose-700` + `عجز`) for negative vault balances. Base layout navigation chrome (sidebar, header, breadcrumbs, drawers, toasts) carries `print:hidden` alongside global `@media print` rules in `static/css/src/app.css` so browser prints (such as payslips and orders) render clean content without app chrome.
- **Branded Error Pages:** `templates/500.html` provides an Arabic RTL fallback error screen without external dependencies.
- **Breadcrumbs & Active Navigation:** Every user-facing route MUST be registered in both `master_data/breadcrumbs.py` (with valid URL names and registered permission codenames) and `master_data/templatetags/erp_tags.py` (`active_nav`).

# Cloudflare R2 & Media Storage Audit

**Project:** WEA Pharma ERP (`c:\D\Cooding\GENERAL\new\WEA`)  
**Audit Mode:** Read-Only Analysis (Zero uploads, zero deletions, zero R2 or DB modifications)  
**Audit Date:** 2026-12-05

---

## 1. Executive Summary & R2 Health Conclusion

**Overall R2 Health: GOOD AT CORE, WITH 2 HIGH-RISK LIFECYCLE BUGS AND 1 CRITICAL CREDENTIAL LEAK.**

- **Verified Live R2 Bucket State (read-only `list_objects_v2`):**
  - **10 total objects** currently exist in Cloudflare R2.
  - **7 database-referenced production attachments** (`attachments/sales/salesorder/2026/12/*.jpg`, 535 KB – 934 KB) are **100% present in R2** (`0` missing DB-referenced files, `0` path anomalies).
  - **3 previously reported unreferenced R2 test objects STILL EXIST** (verified timestamps `2026-12-05T06:15:24Z–29Z`):
    1. `contacts/attachments/c_doc.pdf` (14 bytes)
    2. `products/thumbnails/prod.png` (82 bytes)
    3. `purchase_orders/attachments/2026/12/invoice.pdf` (34 bytes)
- **Production Fail-Closed Guarantee:** **VERIFIED.** `config/settings.py:256-267` raises `RuntimeError` if `DJANGO_ENV=production` and either `MEDIA_STORAGE_MODE != 'r2_strict'` or any R2 credential is missing. Local `/media/` serving (`config/urls.py:92-108`) raises `Http404` whenever `IS_PRODUCTION` or `R2_ENABLED` is True.
- **Unreferenced Local Media Reconciliation:** **86 files** exist in local `media/` (and are currently **tracked in Git**!):
  - **7** are local copies of the 7 DB-referenced R2 files.
  - **1** is a Windows duplicate copy (`37aff851a2f9_IMG_20261201_210225 (1).jpg`, 535,993 bytes).
  - **6** local product thumbnails (`ge1_thumbnail.jpg`, `le1_thumbnail.jpg`, `pu1_thumbnail.jpg`, `so1_thumbnail.jpg`, `st1_thumbnail.jpg`, `ul1_thumbnail.jpg`) **match real `catalog.Product.sku_code` records** (`GE1`, `LE1`, `PU1`, `SO1`, `ST1`, `UL1`) whose `thumbnail` DB field is currently empty (`''`)! **Do NOT delete these without business confirmation.**
  - **64+** are tiny test-run artifacts (`attachments/2026/11/*.pdf` 13 bytes × 11; `attachments/contacts/contact/2026/11/*.pdf` 55 bytes × 2; `visits/evidence/2026/11/*.jpg` 825 bytes × 51; `products/thumbnails/test.gif` 43 bytes).
- **Critical/High Storage Issues Found:**
  - **CRITICAL (cross-referenced as `OPS-01`):** Live Cloudflare R2 Access Key & Secret Key are committed in Git inside `.env.production.example` and `.env.local.example`!
  - **HIGH (`R2-01`):** Uncaught `R2StorageError` & post-commit attachment validation failures across 12 financial/order views cause HTTP 500s after DB commit or duplicate vendor payments on retry.
  - **HIGH (`R2-02`):** `Product.thumbnail` replacement/clear (`catalog/views.py:286-305`) runs outside `transaction.atomic()`, causing `transaction.on_commit()` to fire immediately before `product.save()` and **permanently leaking every replaced/cleared thumbnail in R2**.

---

## 2. Storage Configuration Verification

| Setting / Mechanism | Location | Verified Behavior | Status |
|---|---|---|---|
| `STORAGES['default']` | `config/settings.py:276-283` | `master_data.storage.CloudflareR2Storage` when `R2_ENABLED`, else `FileSystemStorage` | **OK** |
| `STORAGES['staticfiles']` | `config/settings.py:280-282` | `django.contrib.staticfiles.storage.StaticFilesStorage` (no cache-busting hashes) | **Improve** (see `PERF-13`) |
| Production Strict R2 Guard | `config/settings.py:256-267` | Raises `RuntimeError` if `IS_PRODUCTION` and (`MEDIA_STORAGE_MODE != 'r2_strict'` or `not R2_ENABLED`). Zero silent local fallback. | **PASS** |
| Local Dev Guard | `config/settings.py:268-274` | Guard checks `if MEDIA_STORAGE_MODE == 'r2_strict':` — setting `MEDIA_STORAGE_MODE=local_dev` without `ALLOW_LOCAL_MEDIA_DEV=1` bypasses guard in local mode | **LOW (`R2-08`)** |
| Test Isolation | `config/settings.py:239, 241, 253-254` | `_IS_TEST_RUN = 'test' in _sys.argv` disables R2 (`R2_ENABLED=False`, `MEDIA_STORAGE_MODE='local_dev'`). Prevents live R2 access during `manage.py test`, **BUT** fragile arg check crashes prod commands containing `'test'` (`OPS-04`) and tests write to repo `MEDIA_ROOT` (`TEST-03`). | **HIGH (`OPS-04`) / MED (`TEST-03`)** |
| R2 S3 Client | `master_data/storage.py:23-142` | `boto3` S3v4, `addressing_style='path'`, `region_name='auto'`, `connect_timeout=10`, `read_timeout=30`, `retries={'max_attempts': 3, 'mode': 'standard'}`, `ContentMD5` + `sha256` metadata + post-PUT `head_object` `ContentLength` check | **STRONG** |
| Private Prefixes & Presigned URLs | `master_data/storage.py:23-29, 193-211` | `PRIVATE_KEY_PREFIXES = ('attachments/', 'contacts/attachments/', 'purchase_orders/attachments/', 'visits/', 'avatars/')` — always forces 300s presigned S3v4 URLs even when `CLOUDFLARE_R2_CUSTOM_DOMAIN` is configured | **STRONG** |
| Local `/media/` Route | `config/urls.py:92-108` | Raises `Http404` when `IS_PRODUCTION` or `R2_ENABLED`; in local dev allowlists only `('branding/', 'products/thumbnails/')` and returns `403` for private prefixes and `..` traversal | **STRONG** |

---

## 3. Complete Inventory of All Media Fields

*(Note: `activities.Visit.photo` was previously removed from `activities/models.py`; residual cleanup references remain in `activities/services.py:1696-1711` and `master_data/media_service.py:179`.)*

| Application | Model | Field | Storage | Visibility | Upload Path (`upload_to`) | URL Mechanism | Authorization / DataScope | Usage |
|---|---|---|---|---|---|---|---|---|
| `master_data` | `CompanyProfile` (`models.py:44`) | `logo` (`ImageField`) | `default_storage` (R2 / Local) | **Public** | `branding/` | Public custom domain URL (or 300s presigned if no domain); `default_storage.open()` in `pdf_core.py:234` | Upload: `settings:branding/manage`; View: Public | Branding settings preview (`branding_settings.html:79`), ReportLab PDF headers (`pdf_core.py:225-241`) |
| `catalog` | `Product` (`models.py:32`) | `thumbnail` (`ImageField`) | `default_storage` (R2 / Local) | **Public** | `products/thumbnails/` | Public custom domain URL (or 300s presigned) | Upload/Clear: `catalog:products/create`, `catalog:products/edit`; View: Public | Product list, detail, edit form (`products_list.html:139`, `product_detail.html:21`, `product_form.html:301`) |
| `accounts` | `User` (`models.py:96`) | `avatar` (`ImageField`) | `default_storage` (R2 / Local) | **Private** (`avatars/` in `PRIVATE_KEY_PREFIXES`) | `avatars/` | **None in app** (no view/template renders it; Admin exposes raw field) | Django Admin only (`accounts/admin.py:186`) | Unused in app UI; unvalidated in Django Admin |
| `contacts` | `ContactAttachment` (`models.py:342`) | `file` (`FileField`) | `default_storage` (R2 / Local) | **Private** (`contacts/attachments/`) | `contacts/attachments/` | Protected `/contacts/attachments/<id>/view/` & `/download/` → 302 presigned R2 URL (300s) or `FileResponse` | Upload: `contacts:contacts/edit` + `can_user_access_object(edit)`; View: `contacts:contacts/view\|list` + `can_user_access_object(view)` | Legacy contact attachments (`contacts/views.py:1938-2035`, `contact_detail.html:1024-1027`) |
| `purchases` | `PurchaseOrderAttachment` (`models.py:359`) | `file` (`FileField`) | `default_storage` (R2 / Local) | **Private** (`purchase_orders/attachments/`) | `purchase_orders/attachments/%Y/%m/` | Protected `/purchases/attachments/<id>/view/` & `/download/` → 302 presigned R2 URL (300s) or `FileResponse` | Upload: `purchases:orders/edit` + `can_user_access_object(edit)`; View: `purchases:orders/view\|list` + `can_user_access_object(view)` | Legacy PO attachments (`purchases/views.py:639-729`) |
| `master_data` | `ERPAttachment` (`models.py:504`) | `file` (`FileField`, `max_length=500`) + `storage_key` | `default_storage` (R2 / Local) | **Private** (`attachments/`) | `attachments/<app>/<model>/%Y/%m/<uuid>_<safe_name>` (via `store_attachment`) | Protected `/attachments/<id>/view/` & `/download/` → 302 presigned R2 URL (300s) or `FileResponse` | `_resolve_parent_object` + `ATTACHMENT_MODEL_MAP` (12 models) RBAC + `can_user_access_object` | Unified attachments for SalesOrder, SalesReturn, Collection, PurchaseOrder, PurchaseReturn, VendorPayment, InventoryMemo, Transfer, VaultTransaction, Contact, Visit, Agreement |

**Bypass Check:** All 6 fields use `default_storage` (none hardcode `FileSystemStorage` or bypass R2). However, **all 6 bypass validation/optimization when uploaded via Django Admin** (`R2-03`).

---

## 4. Live Media Inventory & Reconciliation (DB vs R2 vs Local)

*Verified read-only against local MySQL mirror (`wea_local`), live Cloudflare R2 (`list_objects_v2`), and local `media/` directory on 2026-12-05. Production MySQL was NOT directly queried; see Section 6 for the read-only production verification command.*

### 4.1 Summary Counts

| Classification | Count | Storage Location | Action Guidance |
|---|---:|---|---|
| **Referenced in DB & Exists in R2** | **7** | R2 + Local `media/` (tracked in Git) | **PRESERVE in R2.** Untrack local copies from Git after verifying R2 backup. |
| **Referenced in DB, Missing in R2** | **0** | — | Healthy. |
| **Referenced in DB, Local-Only (Not in R2)** | **0** | — | Healthy. |
| **Unreferenced R2 Test Objects** | **3** | R2 only | Confirmed test objects (14B, 34B, 82B). Candidate for manual deletion only after explicit owner approval. |
| **Potential Legitimate Product Thumbnails (Unreferenced in DB)** | **6** | Local `media/products/thumbnails/` | Match active `Product.sku_code` (`GE1`, `LE1`, `PU1`, `SO1`, `ST1`, `UL1`) whose `thumbnail` field is empty! **Review with business before deleting or re-attaching.** |
| **Duplicate Local File** | **1** | Local `media/attachments/sales/salesorder/2026/12/` | `37aff851a2f9_IMG_20261201_210225 (1).jpg` (exact 535,993-byte duplicate of DB-referenced file). |
| **Likely Test Fixtures / Test-Run Artifacts (Local-Only)** | **65** | Local `media/` (tracked in Git) | 11 × 13B PDFs (`attachments/2026/11/`), 2 × 55B PDFs (`attachments/contacts/contact/2026/11/`), 51 × 825B JPEGs (`visits/evidence/2026/11/`), 1 × 43B `test.gif`. |
| **Uncertain / Demo Local-Only Files** | **7** | Local `media/products/thumbnails/` & `contacts/attachments/` | `para500_thumbnail.jpg`, `wea_c1000_thumbnail.jpg`, `wea_zinc_thumbnail.jpg` (seed demo SKUs), `1790715467_thumbnail.jpg` (×2, same 4,064B size as `ge1_thumbnail.jpg`), `1790715464_86561.jpg` (106 KB), `download.png` (121 KB). |

### 4.2 Complete R2 Object Inventory (10 Objects Verified via Read-Only `list_objects_v2`)

| R2 Object Key | Size (Bytes) | Last Modified (UTC) | Classification | DB Reference (`wea_local`) |
|---|---:|---|---|---|
| `attachments/sales/salesorder/2026/12/2117c482bf00_IMG_20261202_185617.jpg` | 934,540 | 2026-12-05T06:29:22Z | **Referenced in DB & Exists in R2** | `master_data.ERPAttachment` |
| `attachments/sales/salesorder/2026/12/37aff851a2f9_IMG_20261201_210225.jpg` | 535,993 | 2026-12-05T06:29:23Z | **Referenced in DB & Exists in R2** | `master_data.ERPAttachment` |
| `attachments/sales/salesorder/2026/12/41c9b76bcf50_IMG_20261203_105256.jpg` | 544,468 | 2026-12-05T06:29:24Z | **Referenced in DB & Exists in R2** | `master_data.ERPAttachment` |
| `attachments/sales/salesorder/2026/12/549b7f05bd34_IMG_20261203_104950.jpg` | 698,878 | 2026-12-05T06:29:25Z | **Referenced in DB & Exists in R2** | `master_data.ERPAttachment` |
| `attachments/sales/salesorder/2026/12/72d72236fe31_IMG_20261203_105450.jpg` | 744,405 | 2026-12-05T06:29:25Z | **Referenced in DB & Exists in R2** | `master_data.ERPAttachment` |
| `attachments/sales/salesorder/2026/12/c495004d37bf_IMG_20261203_104744.jpg` | 637,581 | 2026-12-05T06:29:26Z | **Referenced in DB & Exists in R2** | `master_data.ERPAttachment` |
| `attachments/sales/salesorder/2026/12/f3395b7e553f_IMG_20261203_110025.jpg` | 832,739 | 2026-12-05T06:29:27Z | **Referenced in DB & Exists in R2** | `master_data.ERPAttachment` |
| `contacts/attachments/c_doc.pdf` | 14 | 2026-12-05T06:15:24Z | **Unreferenced R2 Test Object** | None |
| `products/thumbnails/prod.png` | 82 | 2026-12-05T06:15:27Z | **Unreferenced R2 Test Object** | None |
| `purchase_orders/attachments/2026/12/invoice.pdf` | 34 | 2026-12-05T06:15:29Z | **Unreferenced R2 Test Object** | None |

### 4.3 Unreferenced Local Product Thumbnails Matched to Real `catalog.Product` Records

| Local File (`media/products/thumbnails/`) | Size (Bytes) | Matched `Product` in `wea_local` | Current `Product.thumbnail` | Classification |
|---|---:|---|---|---|
| `ge1_thumbnail.jpg` | 4,064 | `#64` (`sku_code='GE1'`, "Geron") | `''` (empty) | **Potential Legitimate Media (Unlinked)** |
| `le1_thumbnail.jpg` | 4,278 | `#68` (`sku_code='LE1'`, "Legatonexx Spray") | `''` (empty) | **Potential Legitimate Media (Unlinked)** |
| `pu1_thumbnail.jpg` | 3,857 | `#66` (`sku_code='PU1'`, "Putalaxy gel") | `''` (empty) | **Potential Legitimate Media (Unlinked)** |
| `so1_thumbnail.jpg` | 4,849 | `#67` (`sku_code='SO1'`, "Soriana V.D") | `''` (empty) | **Potential Legitimate Media (Unlinked)** |
| `st1_thumbnail.jpg` | 5,084 | `#63` (`sku_code='ST1'`, "Steps") | `''` (empty) | **Potential Legitimate Media (Unlinked)** |
| `ul1_thumbnail.jpg` | 3,985 | `#65` (`sku_code='UL1'`, "Ultrahumudin Cream") | `''` (empty) | **Potential Legitimate Media (Unlinked)** |

---

## 5. Detailed R2 & Media Reliability Findings

### [R2-01] Uncaught `R2StorageError` & Post-Commit Attachment Failures Cause HTTP 500s and Duplicate Financial Records
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `sales/views.py:459-465, 626-627, 1126-1127, 2159-2160`; `purchases/views.py:300-308, 426-427, 1218-1219`; `treasury/views.py:290-312, 1132-1133, 1400-1401, 1476-1477`; `inventory/views.py:710-727, 970-971`.
- **Actual Evidence:** All 12 transactional create/edit views commit the financial/order service *before* calling `store_attachments_from_request(obj, request)`, and none catch `R2StorageError` (`IOError` subclass). Worse, if `store_attachments_from_request` raises `ValidationError` (e.g., invalid file extension or >10 MB), the outer `except ValidationError` re-renders the create form with an error message even though the order/collection/vendor payment is **already committed** (and in `treasury/views.py:290-309`, `vendor_payment_consumed` is not yet marked, so retrying creates a duplicate vendor payment!).
- **Why It Matters:** A transient Cloudflare R2 outage or an invalid attachment causes either an unhandled HTTP 500 after financial commit or duplicate financial transactions when users resubmit.
- **Affected Modules / Workflows:** `sales`, `purchases`, `treasury`, `inventory`.
- **Expected Impact:** Duplicate payments/orders and HTTP 500s during R2 blips.
- **Recommended Solution:** (1) Call `validate_uploaded_file()` on all `request.FILES.getlist('attachments')` *before* calling the business service so invalid files fail before DB commit. (2) After DB commit, wrap `store_attachments_from_request()` in `try / except (ValidationError, R2StorageError)` and redirect to the created record's detail page with a warning message so the user never resubmits the financial form.
- **Production Access Needed:** No.
- **Verification:** Mock `CloudflareR2Storage._save` to raise `R2StorageError` during `POST /sales/orders/create/` and `POST /treasury/payments/create/`; assert HTTP 302 to detail page with warning (no 500, no duplicate on retry). Test invalid `.txt` attachment and assert 0 orders/payments created.

---

### [R2-02] `Product.thumbnail` Replacement/Clear Leaks Old Objects in R2 Permanently (Autocommit `on_commit` Bug)
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `catalog/views.py:286-305`, `master_data/media_service.py:222-226, 354-382`
- **Actual Evidence:** `product_edit` runs outside `transaction.atomic()` and calls `clear_model_file(product, 'thumbnail')` / `replace_model_file(...)` *before* `product.save()`. Inside `media_service.py:372`, `schedule_storage_deletion(old_key)` registers `transaction.on_commit(fn)`, which in autocommit mode executes **immediately** while the DB still holds `old_key`. `is_storage_key_referenced(old_key)` returns `True` and skips deletion permanently.
- **Why It Matters:** Every product thumbnail replacement or clear leaks the old object in R2 forever, and failed saves inflate R2 usage metrics.
- **Affected Modules / Workflows:** `catalog`, `master_data`.
- **Expected Impact:** Unbounded orphan thumbnail growth in R2.
- **Recommended Solution:** Wrap the `replace_model_file`/`clear_model_file` + `product.save()` block in `catalog/views.py:286-305` inside `with transaction.atomic():` (matching `SettingsService.update_company_profile`).
- **Production Access Needed:** No.
- **Verification:** Unit test `product_edit` replacing and clearing a thumbnail and assert `default_storage.exists(old_key) is False`.

---

### [R2-03] Django Admin Uploads Bypass All Media Validation, Optimization, Size Limits, and R2 Metrics
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `accounts/models.py:96`, `catalog/models.py:32`, `contacts/models.py:342`, `master_data/models.py:44, 504`, `purchases/models.py:359` (none define `validators=[...]`) and their `admin.py` registrations.
- **Why It Matters:** Staff/superusers uploading through `/admin/` bypass `validate_uploaded_file` (10 MB cap, extension allowlist, magic-byte check) and `optimize_image_bytes`. Uploading a huge file reads it fully into WSGI RAM inside `CloudflareR2Storage._save`, and replacing files in Admin does not schedule old-key deletion.
- **Affected Modules / Workflows:** Django Admin across `accounts`, `catalog`, `contacts`, `master_data`, `purchases`.
- **Expected Impact:** Potential storage bloat, unvalidated file types (`.svg`/`.html`), and RAM spikes.
- **Recommended Solution:** Attach a reusable Django field validator (size + extension + magic bytes) to all 6 `FileField`/`ImageField` definitions or route Admin `save_model` through `media_service`.
- **Production Access Needed:** No.
- **Verification:** Submit `.html` and >10 MB files to `ProductAdmin` / `ContactAttachmentAdmin` in tests and assert form validation rejects both.

---

### [R2-04] Rolled-Back `transaction.atomic()` Blocks After `store_attachment()` Leave Orphaned Objects in R2
- **Severity:** MEDIUM | **Confidence:** HIGH CONFIDENCE
- **Location:** `master_data/media_service.py:270-294`, `inventory/views.py:701-712`
- **Actual Evidence:** `store_attachment()` deletes `saved_key` only if `ERPAttachment.objects.create()` itself raises. If a caller uploads multiple files inside `transaction.atomic()` and file #3 fails validation or a later DB step raises, Django rolls back the `ERPAttachment` rows while files #1 and #2 remain orphaned in R2.
- **Why It Matters:** Silently creates unreferenced orphan objects in R2.
- **Affected Modules / Workflows:** `master_data`, `inventory`, any atomic caller of `store_attachment`.
- **Expected Impact:** Unreferenced R2 objects accumulating over time.
- **Recommended Solution:** Validate all files upfront in `store_attachments_from_request()` before uploading any to R2, and track uploaded keys so an outer rollback deletes them.
- **Production Access Needed:** No.
- **Verification:** Test `store_attachments_from_request` with `[valid.png, invalid.txt]` inside `transaction.atomic()` and assert 0 objects remain in storage.

---

### [R2-05] Missing `CacheControl` Headers on R2 Objects & Unencoded Non-ASCII Keys in Custom Domain URLs
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `master_data/storage.py:128-135, 196-198`; `master_data/attachment_views.py:304`; `contacts/views.py:2015`; `purchases/views.py:709`
- **Actual Evidence:** `put_object()` omits `CacheControl`; `url()` uses `urljoin(f'{base}/', key)` without `quote(key, safe='/')` despite `sanitize_filename` allowing Arabic characters (`\u0600-\u06FF`); presigned 302 redirect responses omit `Cache-Control: private, no-store`.
- **Why It Matters:** Suboptimal CDN edge caching for public branding/thumbnails, potential proxy caching of private 302 presigned redirects, and non-RFC-3986 URLs for Arabic filenames.
- **Affected Modules / Workflows:** `master_data`, `catalog`, `contacts`, `purchases`.
- **Expected Impact:** Higher R2 Class B operations and potential broken public URLs with Arabic filenames.
- **Recommended Solution:** Set `CacheControl='private, no-store'` for private prefixes and `'public, max-age=86400'` for public keys in `_save()`; percent-encode `key` with `quote(key, safe='/')` in `url()`; set `Cache-Control: private, no-store` on all 302 presigned redirects.
- **Production Access Needed:** No.
- **Verification:** Unit test `put_object` kwargs for `CacheControl` and `url()` with Arabic filenames.

---

### [R2-06] `R2StorageConfig` Recalculate Double-Counts Deduplicated Bytes & Omits Non-`ERPAttachment` Models
- **Severity:** LOW | **Confidence:** CONFIRMED
- **Location:** `master_data/attachment_views.py:76-85`
- **Actual Evidence:** `ERPAttachment.objects.aggregate(total_bytes=Sum('file_size_bytes'))` sums duplicate rows sharing the same `storage_key` and ignores `CompanyProfile.logo`, `Product.thumbnail`, `ContactAttachment`, `PurchaseOrderAttachment`, `User.avatar`.
- **Recommended Solution:** Deduplicate by `storage_key` (`values('storage_key').annotate(sz=Max('file_size_bytes')).aggregate(total=Sum('sz'))`) and clarify scope in UI.
- **Production Access Needed:** No.
- **Verification:** Create 2 deduplicated `ERPAttachment`s sharing 1 key; trigger `recalculate`; assert tracked bytes equal 1× file size.

---

### [R2-07] `accounts.User.avatar` Has No Protected View & `ERPAttachment.is_public` Is Dead Metadata
- **Severity:** LOW | **Confidence:** CONFIRMED
- **Location:** `accounts/models.py:96`, `master_data/models.py:511`
- **Actual Evidence:** `avatars/` is in `PRIVATE_KEY_PREFIXES` and blocked on `/media/`, yet has no authenticated serving endpoint; `ERPAttachment.is_public` is never read anywhere.
- **Recommended Solution:** Hide `User.avatar` from Admin until a protected endpoint exists; mark `ERPAttachment.is_public` deprecated/read-only.
- **Production Access Needed:** No.

---

### [R2-08] Non-Production `MEDIA_STORAGE_MODE=local_dev` Bypasses `ALLOW_LOCAL_MEDIA_DEV=1` Guard
- **Severity:** LOW | **Confidence:** CONFIRMED
- **Location:** `config/settings.py:268-274`
- **Actual Evidence:** In `DJANGO_ENV=local`, setting `MEDIA_STORAGE_MODE=local_dev` without `ALLOW_LOCAL_MEDIA_DEV=1` bypasses the `if MEDIA_STORAGE_MODE == 'r2_strict':` check.
- **Recommended Solution:** Raise `RuntimeError` whenever `not IS_PRODUCTION and not R2_ENABLED and not ALLOW_LOCAL_MEDIA_DEV and not _IS_TEST_RUN` regardless of `MEDIA_STORAGE_MODE`.
- **Production Access Needed:** No.

---

## 6. Safe Read-Only Production Verification Command

Because production MySQL is not accessed from this local audit session, run the following **100% read-only** command on PythonAnywhere to confirm production DB references match the 7 verified R2 objects:

```bash
cd /home/Projecting/WEA && source ~/.virtualenvs/myenv/bin/activate
python manage.py audit_r2_media
```

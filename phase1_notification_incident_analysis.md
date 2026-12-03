1. **Confirmed Root Cause (vs. Secondary Contributors):**
   - **Confirmed Primary Root Cause:** Read-only `PRAGMA integrity_check` on `WEA/db.sqlite3` (commit `cd2c7a1`, `"online backup 12/2/2026"`) proves **SQLite secondary-index B-tree corruption (`django.db.utils.DatabaseError: database disk image is malformed`) across all 11 indexes on `notifications_notification`** (plus secondary indexes on `accounts_securityauditlog`, `notifications_pushdeliveryattempt`, and `activities_visit`). Specifically, `notifications_notification` indexes contain a **ghost index entry for non-existent row `id=506`** and omit rows `[182, 265]`, while **100% of the 610 base-table rows are intact** (`SELECT * ... NOT INDEXED` succeeds with zero data loss; repairable via `REINDEX`).
   - **Highly Likely Trigger of Corruption:** Repeated raw binary file copies / git syncs of `db.sqlite3` (`83–85 MB`) across PythonAnywhere's NFS filesystem while WSGI workers actively wrote multi-index `Notification`, `SecurityAuditLog`, and `Visit` records.
2. **Why Push Notifications Continued Arriving While `/notifications/` Failed:**
   - **Per-channel error isolation** in services.py runs `InAppDatabaseChannel` and `ExternalPushChannelAdapter` in separate `try/except` blocks—even if DB notification creation fails, FCM HTTP v1 dispatch still runs.
   - **INSERT vs. SELECT asymmetry:** Appending new rows (`id=712..714`) only touches tail pages, and `ExternalPushChannelAdapter` reads `notifications_notificationdevice` (100% clean B-tree, 16 active devices) and posts directly to `fcm.googleapis.com`. Android's `AppFirebaseMessagingService` displays the OS tray alert without calling Django.
   - **Opening `/notifications/`** (views.py) traverses `notif_recip_created_idx`, `notif_recip_read_created_idx`, or `notifications_notification_module_*` (and runs `USE TEMP B-TREE FOR LAST TERM OF ORDER BY` on `ORDER BY created_at DESC, id DESC`), crashing immediately with `DatabaseError: database disk image is malformed` whenever SQLite hits ghost index entry `506` (reproduced read-only on `User 1` module filters, unread full scan, and pagination).
   - **Why tapping pushes didn't crash either:** On PythonAnywhere's SQLite (< 3.35, no `INSERT ... RETURNING`), `Notification.objects.bulk_create()` in channels.py leaves `notif.pk = None` (**confirmed on 671 of 692 `PushDeliveryAttempt` rows having `notification_id = NULL`**), setting `open_url = target_url` (e.g., `/visits/221698/`). Additionally, nativePushTemplates.ts prioritizes `target_url` ahead of `open_url`, bypassing `/notifications/<pk>/open/` on push taps.
3. **Projects Involved:** **Both** — the database error originates in **Project 1 (`WEA` SQLite index corruption + `bulk_create` PK loss + synchronous write amplification)**, while **Project 2 (`app builder`)** contributes **duplicate Java+JS `devices/register/` writes on page load**, **omitted `device_uid`**, **inverted `target_url` vs. `open_url` tap priority**, and **destructive `FirebaseMessaging.deleteToken()` on logout**.
4. **Multiple Accounts / Multiple Phones Contribution:** **Yes (Confirmed in `db.sqlite3`)** — 16 active Android devices across 14 users are live (`User 1` on 2 phones simultaneously; `vivo V2440` shared across `user=91` and `user=90`; duplicate tokens on `samsung SM-T585` for `user=95`). Because `NativePushManager.java` registers first without `device_uid` and `NotificationService.register_device()` (services.py) exits early on its fast-path without saving `device_uid`, **`device_uid` is `''` on all 16 devices**, disabling stale-token cleanup. Furthermore, `<a href="/logout/">` in base.html races against async JS `/devices/unregister/` (notifications_client.js), leaving logged-out users' tokens `is_active=True`.
5. **Files to Change in `WEA`:**
   - `notifications/management/commands/repair_sqlite_indexes.py` *(new safe `.backup` + `REINDEX` + `integrity_check` command)*
   - notifications/channels.py *(populate `notif.pk` when `can_return_rows_from_bulk_insert` is `False`)*
   - notifications/services.py *(persist `device_uid` on fast-path; support token/\`device_uid\` logout deactivation)*
   - accounts/views.py, templates/layouts/base.html, static/js/notifications_client.js *(synchronous token unbinding on `/logout/`; stop calling `AndroidPush.unregisterDevice()` on web logout)*
   - notifications/models.py + migration `0005` *(include `-id` in composite indexes, drop redundant single-column indexes)*
   - notifications/fcm_provider.py & notifications/views.py *(batch post-send DB writes; graceful `DatabaseError` handling)*
6. **Files to Change in `app builder`:**
   - server/src/engine/nativePushTemplates.ts *(prioritize `open_url` before `target_url` on Android & iOS; persist native `device_uid`; stop calling `FirebaseMessaging.deleteToken()` in `unregisterDevice()`)*
   - server/src/engine/runtimeTemplate.ts *(prioritize `open_url`; remove duplicate unauthenticated `fetch(PUSH_WEBHOOK)`)*
   - server/src/engine/capacitorGenerator.ts *(optional main-frame HTTP 5xx diagnostic/fallback handling)*
7. **Missing Information Before Phase 2 (Optional Verification):**
   - PythonAnywhere `/var/log/projecting.pythonanywhere.com.error.log` (to confirm whether transient `OperationalError: database is locked` also occurred alongside `database disk image is malformed`) and `sqlite3.sqlite_version` on PythonAnywhere.
8. **Recommended Safe Fix Sequence:**
   1. Repair SQLite indexes safely via verified `.backup` + `REINDEX` (local, then PythonAnywhere while Web App is paused) — **zero data loss, no mobile rebuild required**.
   2. Deploy WEA backend/JS fixes (`bulk_create` PK fix, `device_uid` persistence, synchronous `/logout/` unbinding, batched FCM audit writes, optimized composite indexes).
   3. Update `app builder` templates (`open_url` deep-link priority, native `device_uid`, non-destructive logout) and build APK/AAB `v1.0.2` when ready to roll out native tap-to-mark-read.,, # Phase 1 — Cross-Project Notification System Incident Analysis\
      \
      \*\*Investigation Date:\*\* 2026-12-02  \
      \*\*Scope:\*\* Read-Only Cross-Project Forensic Investigation (Zero Code, Config, or Database Mutations)  \
      \*\*Projects Inspected:\*\*\
      \- \*\*Project 1 (Django Backend):\*\* \`c:\D\Cooding\GENERAL\new\WEA\` (Production host: \`https\://projecting.pythonanywhere.com\`)\
      \- \*\*Project 2 (Mobile App Builder):\*\* \`c:\D\Cooding\GENERAL\new\app builder\` (Generated Android/iOS Capacitor wrapper: \`com.acme.WEA\`, v1.0.0 / v1.0.1)\
      \
      \---\
      \
      \## 1. Executive Summary\
      \
      Yesterday's incident—where opening the notification route (\`/notifications/\` or filtered/paginated inbox endpoints) displayed a \*\*database error\*\* while \*\*push notifications continued to be sent and arrive on mobile phones\*\*—has a \*\*forensically confirmed primary root cause\*\* backed by direct read-only inspection of the production SQLite backup (\`db.sqlite3\` from commit \`cd2c7a1\`, \`"online backup 12/2/2026"\`), plus \*\*three confirmed architectural mechanisms\*\* across both projects that explain the exact symptom split:\
      \
      1\. \*\*Confirmed Primary Root Cause — SQLite Secondary-Index B-Tree Corruption (\`sqlite3.DatabaseError: database disk image is malformed\`) on \`notifications_notification\`:\*\*\
      &#x20;  \- All \*\*610 rows\*\* in the \`notifications_notification\` base table are \*\*100% intact\*\* (\`SELECT \* FROM notifications_notification NOT INDEXED\` succeeds without error; zero data loss).\
      &#x20;  \- However, \`PRAGMA integrity_check\` proves that \*\*all 11 secondary indexes on \`notifications_notification\`\*\* (along with secondary indexes on \`accounts_securityauditlog\`, \`notifications_pushdeliveryattempt\`, and \`activities_visit\`) are corrupted/out-of-sync with their base tables (\`wrong # of entries in index\`, \`Page 20725: never used\`).\
      &#x20;  \- Specifically, \`notifications_notification\` indexes contain a \*\*dangling/ghost index entry for non-existent \`id=506\`\*\* (created during yesterday's 2026-12-01 / 2026-12-02 production activity) and are missing base-table rows \`[182, 265]\`.\
      &#x20;  \- Whenever Django's \`/notifications/\` view (\`notifications_inbox\`) or \`/api/v1/notifications/\` queries traverse one of those corrupted index B-trees across row \`506\`—including \*\*any module filter\*\* (\`?module=sales\`, \`activities\`, \`contacts\`, etc.), \*\*unread full scans\*\*, \*\*pagination\*\* (\`?page=4\`), or \*\*older SQLite \`TEMP B-TREE\` sorting on \`ORDER BY created_at DESC, id DESC\`\*\* for \`User 1\` (\`wea.pharm2020@gmail.com\`)—SQLite immediately throws \*\*\`django.db.utils.DatabaseError: database disk image is malformed\`\*\*.\
      \
      2\. \*\*Why Push Notifications Continued Arriving Successfully on Phones (Confirmed):\*\*\
      &#x20;  \- \*\*Per-channel exception isolation (\`notifications/services.py:387-396\`):\*\* \`NotificationService.\_dispatch_now()\` executes \`InAppDatabaseChannel\` and \`ExternalPushChannelAdapter\` in separate \`try...except Exception\` blocks. Even if \`InAppDatabaseChannel\` throws \`DatabaseError\`, \`ExternalPushChannelAdapter\` still runs using in-memory \`Notification\` objects and dispatches live HTTP v1 pushes to Firebase (\`fcm.googleapis.com\`).\
      &#x20;  \- \*\*INSERT vs. SELECT index-page asymmetry:\*\* Appending new rows (\`id=712..714\` at \`2026-12-02 13:22:05\`) writes to the rightmost B-tree pages without reading historical corrupt index entries, and \`ExternalPushChannelAdapter\` reads \`notifications_notificationdevice\` (whose B-tree is 100% clean, 16 active devices).\
      &#x20;  \- \*\*Zero Django dependency on push receipt:\*\* Android's \`AppFirebaseMessagingService\` renders OS tray alerts directly from the FCM payload without calling Django.\
      &#x20;  \- \*\*Silent \`bulk_create\` PK loss + Native Deep-Link Priority Bug bypassed \`/notifications/\<pk>/open/\`:\*\* On PythonAnywhere's SQLite version (< 3.35, no \`INSERT ... RETURNING\`), \`Notification.objects.bulk_create()\` leaves \`notif.pk = None\` (\*\*confirmed on 671 of 692 \`PushDeliveryAttempt\` rows having \`notification_id = NULL\`\*\*), causing \`open_url\` to fall back directly to \`target_url\` (e.g., \`/visits/221698/\`). Simultaneously, \`NativePushManager.java\` in App Builder prioritizes \`target_url\` ahead of \`open_url\`, so tapping push notifications opened \`/visits/...\` directly rather than \`/notifications/...\`!\
      \
      3\. \*\*How \`db.sqlite3\` Became Corrupted & Compounding Cross-Project Bugs (Confirmed / Highly Likely):\*\*\
      &#x20;  \- \*\*Operational cause (Highly Likely):\*\* \`db.sqlite3\` (85.4 MB) is hosted on PythonAnywhere's NFS filesystem (\`DELETE\` journal mode) and was repeatedly copied/downloaded/committed over active WSGI traffic (\`12\` binary \`db.sqlite3\` commits on 2026-12-01–2026-12-02). Copying or replacing a live SQLite file while WSGI workers hold open descriptors or an active \`-journal\` on NFS causes classic index/table B-tree desynchronization (\`wrong # of entries in index\`).\
      &#x20;  \- \*\*Write-amplification & App Builder contributors (Confirmed):\*\*\
      &#x20;    1\. Every WebView page load fires \*\*two concurrent \`POST /api/v1/notifications/devices/register/\` writes\*\* (\`NativePushManager.java\` in Java without \`device_uid\`, plus \`notifications_client.js\` 50 ms later with \`device_uid\`).\
      &#x20;    2\. Because \`NativePushManager.java\` omits \`device_uid\` and \`NotificationService.register_device()\` (\`services.py:505-516\`) returns early on its fast-path without updating \`device_uid\`, \*\*\`device_uid\` is empty (\`''\`) on all 16 production devices\*\*, completely disabling stale-token cleanup and leaving duplicate active tokens on reinstalled/multi-account phones (\`vivo V2440\`, \`samsung SM-T585\`).\
      &#x20;    3\. Every business event performs synchronous FCM HTTP network calls + \`2 × N\` SQLite writes (\`device.save()\` + \`PushDeliveryAttempt.create()\`) + \`11\`-index maintenance on \`notifications_notification\` inside the WSGI worker's \`transaction.on_commit\` hook.\
      \
      \---\
      \
      \## 2. Architecture Overview\
      \
      \`\`\`mermaid\
      flowchart TD\
      &#x20;   subgraph WEA["Project 1: WEA Django Backend (PythonAnywhere SQLite)"]\
      &#x20;       EV["Domain Action / Signal / SecurityAuditLog"] -->|"transaction.on_commit"| EMIT["NotificationService.emit() & \_dispatch_now()"]\
      &#x20;       EMIT -->|"Channel 1 (isolated try/except)"| CH1["InAppDatabaseChannel: Notification.objects.bulk_create()"]\
      &#x20;       CH1 --> DBN[("notifications_notification (610 rows, 11 indexes — CORRUPT INDEXES)")]\
      &#x20;       EMIT -->|"Channel 2 (isolated try/except)"| CH2["ExternalPushChannelAdapter -> FCMProvider"]\
      &#x20;       CH2 --> DBD[("notifications_notificationdevice (16 rows — CLEAN)")]\
      &#x20;       CH2 --> DBP[("notifications_pushdeliveryattempt (692 rows)")]\
      &#x20;       INBOX["GET /notifications/ & /api/v1/notifications/\*"] -->|"SELECT USING CORRUPT INDEX"| DBN\
      &#x20;       REG["POST /api/v1/notifications/devices/register/"] --> DBD\
      &#x20;   end\
      \
      &#x20;   subgraph FCM["Google Firebase Cloud Messaging"]\
      &#x20;       FCMA["FCM HTTP v1 API (projects/wea-pharma-mobile/messages:send)"]\
      &#x20;   end\
      \
      &#x20;   subgraph APP["Project 2: Generated Android App (com.acme.WEA v1.0.1)"]\
      &#x20;       FMS["AppFirebaseMessagingService.onMessageReceived()"]\
      &#x20;       TRAY["Android OS Notification Tray"]\
      &#x20;       NPM["NativePushManager.java (AndroidPush JS Bridge + Background HTTP Sync)"]\
      &#x20;       WV["MainActivity WebView (ERPNotificationsClient in notifications_client.js)"]\
      &#x20;   end\
      \
      &#x20;   CH2 -->|"HTTPS OAuth2 JWT"| FCMA\
      &#x20;   FCMA -->|"Push Payload (title, body, target_url, open_url)"| FMS\
      &#x20;   FMS -->|"Background/Killed"| TRAY\
      &#x20;   FMS -->|"Foreground"| WV\
      &#x20;   TRAY -->|"Tap: reads target_url BEFORE open_url"| WV\
      &#x20;   WV -->|"Navigation to /notifications/"| INBOX\
      &#x20;   NPM -->|"1. onPageFinished Java POST (no device_uid)"| REG\
      &#x20;   WV -->|"2. +50ms JS POST (with device_uid)"| REG\
      \`\`\`\
      \
      \### Component Responsibilities\
      \
      \| Layer | Key Files | Role |\
      \|---|---|---|\
      \| \*\*Event Emitters\*\* | [hooks.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/hooks.py), [signals.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/signals.py), [formatters.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/formatters.py) | Maps \`SecurityAuditLog\` and model signals across 11 ERP apps (61 event codes) to Arabic titles/bodies and canonical \`route_key\` destinations. |\
      \| \*\*Recipient & Scope Engine\*\* | [services.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/services.py) (\`resolve_recipients\`) | Enforces 4-layer filtering: active user + role rule (\`RoleNotificationRule\`) + RBAC permission + \`ScopeResolutionService\` (\`OWN\`/\`BRICK\`/\`AREA\`/\`ALL\`). |\
      \| \*\*Delivery Channels\*\* | [channels.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/channels.py), [fcm_provider.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/fcm_provider.py) | \`InAppDatabaseChannel\` writes \`Notification\` rows; \`ExternalPushChannelAdapter\` queries active \`NotificationDevice\` rows and sends FCM HTTP v1 payloads via service-account RS256 JWT. |\
      \| \*\*Inbox & REST API\*\* | [views.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/views.py), [urls.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/urls.py), [api_urls.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/api_urls.py) | HTML routes \`/notifications/\` and \`/notifications/\<pk>/open/\`; JSON routes \`/api/v1/notifications/{,unread-count/,summary/,\<pk>/read/,read-all/,devices/register/,devices/unregister/}\`. |\
      \| \*\*Web Frontend Client\*\* | [notifications_client.js]\(file:///c:/D/Cooding/GENERAL/new/WEA/static/js/notifications_client.js), [base.html]\(file:///c:/D/Cooding/GENERAL/new/WEA/templates/layouts/base.html) | Polls \`/api/v1/notifications/unread-count/\` every 45s, renders header bell sheet, bridges with \`window\.Capacitor.Plugins.PushNotifications\` / \`window\.AndroidPush\`, intercepts logout clicks. |\
      \| \*\*Generated Mobile Shell\*\* | [capacitorGenerator.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/capacitorGenerator.ts), [nativePushTemplates.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/nativePushTemplates.ts), [runtimeTemplate.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/runtimeTemplate.ts) | Generates \`MainActivity.java\`, \`NativePushManager.java\`, \`AppFirebaseMessagingService.java\`, and \`NativePushManager.swift\` wrapping \`https\://projecting.pythonanywhere.com/\` inside a persistent cookie-backed WebView. |\
      \
      \---\
      \
      \## 3. Incident Analysis: Why Push Worked While \`/notifications/\` Failed\
      \
      Push delivery and opening \`/notifications/\` execute \*\*completely decoupled code and database paths\*\*:\
      \
      1\. \*\*Channel-Level Exception Isolation (\`WEA/notifications/services.py:387-396\`):\*\*\
      &#x20;  \`\`\`python\
      &#x20;  for channel in ACTIVE_CHANNELS:\
      &#x20;      try:\
      &#x20;          channel.deliver(to_create)\
      &#x20;      except Exception:\
      &#x20;          logger.exception("Notification channel delivery failure: %s", channel.\_\_class\_\_.\_\_name\_\_)\
      &#x20;  \`\`\`\
      &#x20;  \`ACTIVE_CHANNELS\` runs \`InAppDatabaseChannel\` first and \`ExternalPushChannelAdapter\` second. Even if \`InAppDatabaseChannel.deliver()\` raises \`DatabaseError\` during \`Notification.objects.bulk_create()\`, the exception is caught and logged, and \`ExternalPushChannelAdapter.deliver(to_create)\` still executes with the in-memory \`Notification\` instances (\`title\`, \`body\`, \`action_url\`, \`recipient_id\`) and sends live FCM pushes.\
      \
      2\. \*\*B-Tree Write Locality vs. Corrupt-Index Read Traversal:\*\*\
      &#x20;  \- Inserting new notifications (\`id=712, 713, 714\` on \`2026-12-02 13:22:05\`) appends to the high-ID end of the table and index leaves without scanning corrupt interior/older entries (\`id=506\`).\
      &#x20;  \- \`ExternalPushChannelAdapter\` queries \`NotificationDevice.objects.filter(user_id__in=recipient_ids, is_active=True)\` (\`notifications_notificationdevice\`), which has \*\*zero index corruption\*\*, and sends HTTPS requests directly to \`fcm.googleapis.com\`.\
      &#x20;  \- Conversely, opening \`/notifications/\` (\`notifications_inbox\` at [views.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/views.py#L87-L120)) executes \`Notification.objects.filter(recipient=request.user).select_related('actor').order_by('-created_at', '-id')\` (plus optional \`module\`/\`read\` filters and \`paginator.count\`). Whenever SQLite's query planner traverses \`notif_recip_created_idx\`, \`notif_recip_read_created_idx\`, or \`notifications_notification_module_d60b6a6e\` across corrupt ghost entry \`id=506\`, SQLite aborts the query with \*\*\`DatabaseError: database disk image is malformed\`\*\*.\
      \
      3\. \*\*Phone Tray Display Requires Zero Backend Calls:\*\*\
      &#x20;  \- When Google's FCM servers deliver the message to Android, \`AppFirebaseMessagingService.onMessageReceived()\` ([nativePushTemplates.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/nativePushTemplates.ts#L1033-L1055)) builds the Android OS notification directly from the FCM \`notification\`/\`data\` payload. Django is not contacted until the user opens the app or navigates to \`/notifications/\`.\
      \
      4\. \*\*Tapping Push Notifications Bypassed \`/notifications/\<pk>/open/\`:\*\*\
      &#x20;  \- Because \`Notification.objects.bulk_create()\` on PythonAnywhere SQLite does not populate \`notif.pk\` (\`can_return_rows_from_bulk_insert = False\` on SQLite < 3.35), [channels.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/channels.py#L79) computed \`open_url = target_url\` (e.g., \`/visits/221698/\`), AND [NativePushManager.java]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/nativePushTemplates.ts#L522-L525) reads \`target_url\` before \`open_url\`. Thus, even tapping a push notification opened \`/visits/221698/\` smoothly, while only navigating to \`/notifications/\` (or filtering/scrolling the bell/inbox) hit the corrupted \`notifications_notification\` indexes!\
      \
      \---\
      \
      \## 4. Backend Findings (\`WEA\`)\
      \
      \### 4.1 \`bulk_create\` Leaves \`notif.pk = None\` on PythonAnywhere SQLite (\*\*Confirmed Bug\*\*)\
      \- \*\*Location:\*\* [channels.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/channels.py#L51-L96)\
      \- \*\*Mechanism:\*\* \`InAppDatabaseChannel.deliver()\` calls \`Notification.objects.bulk_create(notifications)\`. On SQLite < 3.35 (standard on older Ubuntu/PythonAnywhere images), SQLite lacks \`INSERT ... RETURNING\`, so Django does \*\*not\*\* set \`.pk\` on the created \`Notification\` instances.\
      \- \*\*Confirmed DB Impact:\*\* Out of \*\*692\*\* \`PushDeliveryAttempt\` records in \`db.sqlite3\`, \*\*671\*\* (every single live push sent on PythonAnywhere from \`2026-11-23\` through \`2026-12-02 13:22:06\`) have \`notification_id = NULL\`! Only the 21 local Windows runs (\`MISSING_FCM_CREDENTIALS\`) had \`notification_id\` populated (\`397\`, \`399\`, \`401\`).\
      \- \*\*Consequences:\*\*\
      &#x20; 1\. Every FCM push payload sent in production has \`notification_id: ""\` and \`open_url: target_url\` instead of \`/notifications/\<pk>/open/\`.\
      &#x20; 2\. Tapping a push never marks the notification as read in \`Notification\` and bypasses \`notification_open\`'s graceful deleted-record/permission fallback ([views.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/views.py#L124-L221)).\
      &#x20; 3\. \`PushDeliveryAttempt.notification\` FK is permanently \`NULL\` in production, severing per-notification delivery auditability.\
      \
      \### 4.2 Index Bloat & \`TEMP B-TREE\` Sort Mismatch on \`Notification\` (\*\*Confirmed\*\*)\
      \- \*\*Location:\*\* [models.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/models.py#L61-L125)\
      \- \`Notification\` defines \*\*11 indexes\*\* on a single table (\`db_index=True\` on \`recipient\` FK, \`actor\` FK, \`event_code\`, \`module\`, \`route_key\`, \`dedupe_key\`, \`is_read\`, \`created_at\` \*\*plus\*\* 3 composite indexes: \`notif_recip_read_created_idx\`, \`notif_recip_created_idx\`, \`notif_recip_dedupe_idx\`).\
      \- Single-column \`recipient_id\` and \`(recipient_id, created_at)\` overlap with \`(recipient_id, is_read, created_at)\`.\
      \- Furthermore, \`Notification.Meta.ordering = ['-created_at', '-id']\` and \`notifications_inbox\` order by \`('-created_at', '-id')\`, while \`notif_recip_created_idx\` only covers \`('recipient', '-created_at')\` without \`'-id'\`. \`EXPLAIN QUERY PLAN\` confirms SQLite must execute \*\*\`USE TEMP B-TREE FOR LAST TERM OF ORDER BY\`\*\*, increasing index scan depth and exposing queries to any corrupt entry in the recipient's index range.\
      \
      \### 4.3 \`register_device\` Fast-Path Drops \`device_uid\` Permanently (\*\*Confirmed Bug\*\*)\
      \- \*\*Location:\*\* [services.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/services.py#L505-L536)\
      \- When \`NativePushManager.java\` registers a device token first without \`device_uid\`, \`NotificationDevice\` is created with \`device_uid=''\`. When \`notifications_client.js\` calls \`register_device\` 50 ms later \*\*with\*\* \`device_uid\`, lines 506–516 check \`existing.user_id == user.pk\`, \`platform\`, \`provider\`, \`app_version\`, \`app_id\`, and \`permission_status\`—\*\*but omit \`existing.device_uid != clean_uid\`\*\*—and return \`existing\` immediately without saving \`device_uid\`!\
      \- \*\*Confirmed DB Impact:\*\* All \*\*16\*\* \`NotificationDevice\` rows in \`db.sqlite3\` have \`device_uid = ''\`. Because \`clean_uid\` is never persisted, lines 525–535 (\`deactivate prior rotated tokens for the same user + physical device installation\`) \*\*never run\*\*.\
      \
      \### 4.4 Synchronous FCM Network Calls & Per-Device DB Writes Inside \`on_commit\` (\*\*Confirmed Reliability Risk\*\*)\
      \- \*\*Location:\*\* [services.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/services.py#L223), [fcm_provider.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/fcm_provider.py#L422-L433)\
      \- Every domain mutation (\`Visit\`, \`SalesOrder\`, \`SecurityAuditLog\`) runs \`\_dispatch_now\` synchronously inside the WSGI worker's \`transaction.on_commit\` hook. For an event with 3 recipients across 4 phones, the HTTP request blocks on 4 sequential HTTPS requests to Google FCM (\`timeout=10s\` each) and executes \`8\` individual SQLite write transactions (\`device.save()\` + \`PushDeliveryAttempt.objects.create()\`), magnifying SQLite lock contention on PythonAnywhere.\
      \
      \### 4.5 Logout Endpoint Never Receives \`device_token\` on Standard HTML Logout (\*\*Confirmed Bug\*\*)\
      \- \*\*Location:\*\* [accounts/views.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/accounts/views.py#L156-L180) vs. [base.html]\(file:///c:/D/Cooding/GENERAL/new/WEA/templates/layouts/base.html#L696-L717) & [notifications_client.js]\(file:///c:/D/Cooding/GENERAL/new/WEA/static/js/notifications_client.js#L116-L129)\
      \- Sidebar/mobile logout buttons are plain \`\<a href="{% url 'logout' %}">\` GET links without \`?device_token=...\`.\
      \- \`notifications_client.js\` attaches a \`click\` listener that fires an async \`fetch('/api/v1/notifications/devices/unregister/', { keepalive: true })\` \*\*without delaying navigation\*\*. \`GET /logout/\` simultaneously calls \`logout(request)\`, invalidating \`sessionid\` and rotating \`csrftoken\`; whenever \`GET /logout/\` wins the race, \`POST /devices/unregister/\` fails with HTTP \`401\`/\`403\` and the \`NotificationDevice\` remains \`is_active=True\` for the logged-out user!\
      \
      \---\
      \
      \## 5. Mobile App Builder Findings (\`app builder\`)\
      \
      \### 5.1 Duplicate / Triple Device Registration on Every Page Load (\*\*Confirmed Bug\*\*)\
      \- \*\*Locations:\*\*\
      &#x20; 1\. [nativePushTemplates.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/nativePushTemplates.ts#L641-L674) (\`NativePushManager.onPageFinished\` -> \`injectCapacitorPushBridgeJs\` + \`syncTokenWithBackendAsync\`)\
      &#x20; 2\. [notifications_client.js]\(file:///c:/D/Cooding/GENERAL/new/WEA/static/js/notifications_client.js#L291-L320) (\`initCapacitorNativePush\` -> \`PushNotifications.register()\` -> \`'registration'\` listener -> \`registerDevice()\`)\
      &#x20; 3\. [runtimeTemplate.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/runtimeTemplate.ts#L387-L404) (\`app-shell.js\` also posts to \`PUSH_WEBHOOK\` without \`X-CSRFToken\` or \`device_uid\` if \`dist/index.html\` runs)\
      \- On Android, \`MainActivity.setupWebView()\` loads \`TARGET_URL\` (\`https\://projecting.pythonanywhere.com/\`). On \*\*every authenticated page navigation\*\* until cached, \`NativePushManager.onPageFinished\`:\
      &#x20; \- Spawns a Java background thread (\`syncTokenWithBackendAsync\`, L326–L392) that \`POST\`s to \`/api/v1/notifications/devices/register/\` \*\*without \`device_uid\`\*\* (keyed in Java \`SharedPreferences\` by \`token:sessionCookieHash\`).\
      &#x20; \- Injects \`window\.Capacitor.Plugins.PushNotifications\` and calls \`window.\_erpNotifClient.initCapacitorNativePush()\`, which fires the JS \`'registration'\` callback 50 ms later (L825) and \`POST\`s a \*\*second\*\* request to \`/api/v1/notifications/devices/register/\` \*\*with \`device_uid\`\*\* (cached in \`sessionStorage\`).\
      \- During account switches or simultaneous multi-phone usage, both POSTs hit SQLite concurrently alongside \`/notifications/\` or \`/home/\` page loads.\
      \
      \### 5.2 Inverted Deep-Link URL Priority in Native Android, iOS & Shell JS (\*\*Confirmed Bug\*\*)\
      \- \*\*Locations:\*\*\
      &#x20; \- Android: [nativePushTemplates.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/nativePushTemplates.ts#L522-L525) and [L691-L693]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/nativePushTemplates.ts#L691-L693)\
      &#x20; \- iOS: [nativePushTemplates.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/nativePushTemplates.ts#L1168-L1171)\
      &#x20; \- App Shell: [runtimeTemplate.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/runtimeTemplate.ts#L410)\
      \- All three extract the tap destination as:\
      &#x20; \`\`\`java\
      &#x20; String rawTarget = extras.getString("target_url",\
      &#x20;     extras.getString("action_url",\
      &#x20;         extras.getString("open_url", "/notifications/")));\
      &#x20; \`\`\`\
      \- Because WEA's FCM payload ([fcm_provider.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/fcm_provider.py#L140-L152)) always sends non-empty \`target_url\` (e.g., \`/sales/1042/\` or \`/visits/221698/\`) \*\*and\*\* \`open_url\` (\`/notifications/418/open/\`), \`target_url\` \*\*always shadows \`open_url\`\*\* on background/killed notification taps!\
      \- By contrast, foreground taps handled by [notifications_client.js]\(file:///c:/D/Cooding/GENERAL/new/WEA/static/js/notifications_client.js#L411) correctly prioritize \`data.open_url || data.target_url\`.\
      \
      \### 5.3 Destructive \`FirebaseMessaging.deleteToken()\` on Logout (\*\*Confirmed Bug\*\*)\
      \- \*\*Location:\*\* [nativePushTemplates.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/nativePushTemplates.ts#L884-L895) (\`AndroidPush.unregisterDevice()\`)\
      \- Calling \`FirebaseMessaging.getInstance().deleteToken()\` on logout destroys the phone's FCM instance token with Google's servers asynchronously, clears \`KEY_FCM_TOKEN\`, and does \*\*not\*\* immediately request a replacement token (\`FirebaseMessaging.getInstance().getToken()\`) when User B logs in immediately afterward on the same WebView session—unless \`onNewToken\` fires in time or the app restarts! Unbinding the user-to-device association in Django (\`NotificationService.unregister_device\`) does \*\*not\*\* require destroying the underlying OS FCM token.\
      \
      \### 5.4 WebView Renders Raw Server HTTP 500 Errors Without Friendly Fallback (\*\*Confirmed\*\*)\
      \- \*\*Location:\*\* [capacitorGenerator.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/capacitorGenerator.ts#L1022-L1031) (\`AppWebViewClient.onReceivedError\`)\
      \- \`onReceivedError\` only catches network/DNS failures (\`WebResourceError\`), redirecting to \`offline.html\`. HTTP 500 responses from Django (\`DatabaseError\`) render directly inside the mobile WebView (showing either Django's yellow \`DEBUG=True\` traceback with \`"DatabaseError at /notifications/ — database disk image is malformed"\` or a raw 500 error page).\
      \
      \---\
      \
      \## 6. Multiple Accounts and Devices Analysis\
      \
      Direct inspection of \`notifications_notificationdevice\` in \`WEA/db.sqlite3\` confirms \*\*16 active Android devices across 14 user accounts\*\*, exhibiting all four multi-device/multi-account patterns in live production:\
      \
      \| Case | Scenario | Production Evidence in \`db.sqlite3\` | Current Behavior & Vulnerabilities |\
      \|---|---|---|---|\
      \| \*\*Case 1\*\* | \*\*Account A on Phone 1, Account B on Phone 2\*\* | 12 distinct rep/manager accounts on dedicated phones (\`OPPO\`, \`Xiaomi\`, \`realme\`, \`HUAWEI\`). | Works cleanly for push delivery (\`ScopeResolutionService\` isolates recipients per role/area/brick). Concurrent usage increases SQLite write frequency via polling + dual \`devices/register/\` POSTs. |\
      \| \*\*Case 2\*\* | \*\*Account A logged in on TWO phones simultaneously\*\* | \`User 1\` (\`wea.pharm2020@gmail.com\`) active on \*\*Device #1 (\`OPPO CPH2505\`)\*\* and \*\*Device #4 (\`Xiaomi Redmi K20 Pro\`)\*\*. | Both phones receive every push (\`PushDeliveryAttempt\` #691 & #692 at \`13:22:05\`–\`13:22:06\`). Marking read on Phone 1 updates \`Notification.is_read\` in DB so Phone 2 sees it on next poll, \*\*except\*\* push taps bypass \`notification_open\` so neither marks it read automatically. |\
      \| \*\*Case 3\*\* | \*\*Account A logs out on Phone 1 -> Account B logs in on Phone 1\*\* | \*\*Device #6 (\`user=91 bni.suief@gmail.com\`, \`vivo V2440\`, \`20:21\`)\*\* & \*\*Device #8 (\`user=90 sales.giza@gmail.com\`, \`vivo V2440\`, \`20:53\`)\*\* — BOTH \`is_active=1\`! | \*\*2 bugs:\*\* (a) If the FCM token rotated (because \`AndroidPush.unregisterDevice()\` called \`deleteToken()\` on logout!), User A's old row \*\*failed to deactivate\*\* due to the \`\<a href="/logout/">\` vs. async \`fetch('/devices/unregister/')\` session-destruction race, leaving \*\*both\*\* User A and User B \`is_active=1\` (though User A's deleted token will fail at FCM on next send); (b) If User A's session expired without clicking logout, User A's token stays active and \*\*delivers User A's pushes to Phone 1\*\* until User B completes login and \`register_device\` reassigns \`NotificationDevice.user\` via \`update_or_create(device_token=token)\`. |\
      \| \*\*Case 4\*\* | \*\*Same user reinstalls/clears data on same phone -> Token rotates\*\* | \*\*Device #15 & #16 (\`user=95 wea.faisal@gmail.com\`, \`samsung SM-T585\`)\*\* registered 4 minutes apart (\`11:56\` and \`12:00\` on \`2026-12-01\`), both \`is_active=1\`. | Because \`device_uid\` is \`''\` on all 16 devices (Section 4.3), stale tokens for the same \`(user, device)\` are not deactivated until FCM eventually returns \`UNREGISTERED\` on a future push attempt. |\
      \
      \---\
      \
      \## 7. Database Findings\
      \
      \### 7.1 Forensic Integrity Check of \`WEA/db.sqlite3\` (\*\*Confirmed\*\*)\
      Running \`PRAGMA integrity_check\` in strict read-only mode (\`?mode=ro\`) on \`WEA/db.sqlite3\` (commit \`cd2c7a1\`, \`"online backup 12/2/2026"\`, \`85,454,848\` bytes, \`20,863\` pages × \`4,096\` bytes, \`journal_mode=delete\`) reveals \*\*index-only B-tree corruption across 4 high-write tables\*\* while \*\*100% of base-table data rows are intact\*\*:\
      \
      1\. \*\*Unused/Orphaned Page:\*\* \`Page 20725: never used\` (appeared between commit \`d404465\` on \`2026-12-01 21:01\` and \`cd2c7a1\` on \`2026-12-02 15:39\`).\
      2\. \*\*\`notifications_notification\` (610 base-table rows; ALL 11 indexes report \`wrong # of entries in index\`):\*\*\
      &#x20;  \- \`notif_recip_created_idx\`, \`notif_recip_read_created_idx\`, \`notif_recip_dedupe_idx\`, \`notifications_notification_route_key_7a8ddb1e\`, \`notifications_notification_created_at_10160fdd\`, \`notifications_notification_dedupe_key_f195c156\`, \`notifications_notification_module_d60b6a6e\`, and \`notifications_notification_event_code_46721040\` \*\*all raise \`sqlite3.DatabaseError: database disk image is malformed\`\*\* when scanned!\
      &#x20;  \- \*\*Exact row discrepancy:\*\* Base table has \`610\` rows; \`notif_recip_created_idx\` has \`609\` entries — missing existing rows \`[182, 265]\` and containing \*\*ghost entry \`[506]\`\*\* (whose row does not exist in the base table). Dereferencing ghost entry \`506\` from any index immediately triggers \`DatabaseError('database disk image is malformed')\`.\
      &#x20;  \- \*\*Exact failing queries reproduced read-only on \`User 1\` (\`wea.pharm2020@gmail.com\`):\*\*\
      &#x20;    \- \`GET /notifications/?module=sales\` (or \`activities\`, \`contacts\`, \`inventory\`, \`purchases\`, \`treasury\`) -> \*\*Immediate crash: \`DatabaseError('database disk image is malformed')\`\*\*.\
      &#x20;    \- \`GET /notifications/?page=4\` (\`OFFSET 75\`, reaching entry #77 = ghost row \`506\` in \`notif_recip_created_idx\`) -> \*\*Immediate crash: \`DatabaseError('database disk image is malformed')\`\*\*.\
      &#x20;    \- Full unread scan (\`WHERE recipient_id=1 AND is_read=0\` without small \`LIMIT\`, or when an older SQLite version populates the \`TEMP B-TREE FOR LAST TERM OF ORDER BY\` before \`LIMIT\`) -> \*\*Immediate crash at entry #71: \`DatabaseError('database disk image is malformed')\`\*\*.\
      3\. \*\*Other Affected Indexes in \`WEA/db.sqlite3\` (Zero Base-Table Data Loss):\*\*\
      &#x20;  \- \`accounts_securityauditlog\`: 8 indexes report \`wrong # of entries in index\` (already present in git history back to \`2026-11-29\`).\
      &#x20;  \- \`notifications_pushdeliveryattempt\`: 3 indexes (\`recipient_id\`, \`notification_id\`, \`device_id\`) report \`wrong # of entries in index\`.\
      &#x20;  \- \`activities_visit\`: \`activities_visit_is_planned_14623e2c\` (1 missing row) and \`visit_cont_date_stat_idx\` (\~95 missing rows).\
      &#x20;  \- \*\*All 60+ base tables\*\* in \`WEA/db.sqlite3\` passed full \`SELECT \*\` row-by-row table scans with \*\*zero errors and zero malformed JSON rows\*\*.\
      \
      \### 7.2 Why Index Corruption Happened on SQLite\
      \- \*\*Hot Binary Copies / Git Sync Over Live NFS Traffic:\*\* Git history shows \`db.sqlite3\` (\`83–85 MB\`) was committed/synced \*\*13 times\*\* between \`2026-12-01 08:53\` and \`2026-12-02 15:39\`, including commit \`cd2c7a1\` (\`online backup 12/2/2026\`). Downloading or uploading \`db.sqlite3\` via SFTP/PythonAnywhere Files tab without SQLite's online backup API (\`sqlite3 .backup\` / \`sqlite3.Connection.backup()\`) while WSGI processes are actively writing \`Visit\`, \`SecurityAuditLog\`, \`Notification\`, and \`PushDeliveryAttempt\` rows captures torn multi-page states across table vs. index pages—or overwrites an open NFS inode while a worker flushes cached pages.\
      \- \*\*Confirmed Safe Repairability:\*\* Because 100% of base-table rows are intact (\`NOT INDEXED\` scans succeed for every table), running SQLite \`REINDEX;\` (plus \`VACUUM;\` / \`.backup\` while WSGI is paused) rebuilds every secondary index cleanly from the intact base tables with \*\*zero data loss\*\*.\
      \
      \---\
      \
      \## 8. Logs and Evidence Summary\
      \
      \### Confirmed Local & Production-Backup Evidence Inspected\
      1\. \*\*Git Commit Timeline (\`WEA\`):\*\*\
      &#x20;  \- \`7d251cb\` (\`2026-12-01 08:53\`): \`update data\` (\`db.sqlite3\` 21.5 MB → 83.6 MB, \`notif_rows=14\`).\
      &#x20;  \- \`003b948\` (\`2026-12-01 15:10\`) → \`d404465\` (\`2026-12-01 21:01\`): 9 commits updating code and \`db.sqlite3\` (\`notif_rows\` grew \`219 → 400\`).\
      &#x20;  \- \`cd2c7a1\` (\`2026-12-02 15:39\`): \`online backup 12/2/2026\` (\`db.sqlite3\` \`84.88 MB → 85.45 MB\`, \`notif_rows=610\`, introduces \`Page 20725: never used\` and ghost notification index entry \`506\`).\
      2\. \*\*Migration State (\`django_migrations\` in \`WEA/db.sqlite3\`):\*\*\
      &#x20;  \- All 4 \`notifications\` migrations (\`0001_initial\` through \`0004_seed_visit_created_rule\`) were applied on \`2026-11-22\` and \`2026-11-25\` (latest overall migration: \`treasury.0008\` on \`2026-11-29 12:03\`). \*\*Schema/unapplied-migration mismatch is ruled out\*\* on this database.\
      3\. \*\*Push Delivery Audit (\`notifications_pushdeliveryattempt\`):\*\*\
      &#x20;  \- \`672\` rows with \`status='sent'\` (latest \`#692\` at \`2026-12-02 13:22:06\` for \`/visits/221698/\` to \`OPPO CPH2505\`, \`Xiaomi Redmi K20 Pro\`, and \`HUAWEI BAH2-L09\`); \`20\` local rows with \`status='skipped'\`, \`error_code='MISSING_FCM_CREDENTIALS'\` (\`2026-12-01 14:42:50\`); \`0\` \`failed\` or \`invalid_token\` rows.\
      4\. \*\*App Builder Database (\`app builder/app-builder.db\` & \`.appbuilder-meta.json\`):\*\*\
      &#x20;  \- App \`b083e266-90ab-40ff-9ec9-064ad52b2749\` (\`name='WEA'\`, \`pkg='com.acme.WEA'\`, \`url='https\://projecting.pythonanywhere.com/'\`, \`v=1.0.1(2)\`, \`templateVersion='2.0.0'\`, last synced/built \`2026-11-29 20:40:47\`, both \`release-apk\` and \`release-aab\` succeeded, \`firebaseProjectId='wea-pharma-mobile'\`).\
      \
      \### Unavailable Runtime Logs (Not Present Locally)\
      \- PythonAnywhere WSGI server logs (\`/var/log/projecting.pythonanywhere.com.error.log\` and \`.server.log\`) are hosted remotely on PythonAnywhere and are not checked into either local workspace.\
      \
      \---\
      \
      \## 9. Security Findings\
      \
      1\. \*\*Strong Existing Controls (Verified):\*\*\
      &#x20;  \- \`notifications_inbox\`, \`notification_open\`, and all \`/api/v1/notifications/\*\` endpoints enforce authentication (\`@login_required\` / \`@api_login_required\`) and strict \`recipient=request.user\` ownership (\`Notification.objects.filter(pk=pk, recipient=request.user)\` — IDOR-safe).\
      &#x20;  \- \`notification_open\` re-validates both RBAC (\`has_perm_or_admin\`) and object-level DataScope (\`ScopeResolutionService.can_access_object\`) at click time before redirecting ([views.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/views.py#L138-L185)).\
      &#x20;  \- \`NativePushManager\` (Android/iOS) validates deep-link hosts against \`TARGET_HOST\` (\`projecting.pythonanywhere.com\`), blocking \`javascript:\`, \`file:\`, \`data:\`, and external open redirects.\
      &#x20;  \- \`api_push_diagnostics\` and \`api_send_test_push\` are SuperAdmin-gated and mask all tokens (\`masked_token\`).\
      2\. \*\*Identified Security Gaps:\*\*\
      &#x20;  \- \*\*Cross-User Push Leakage Window After Logout / Session Expiry (Medium-High):\*\* Because \`\<a href="/logout/">\` races with async JS \`devices/unregister/\` (and expired sessions never call \`unregister\`), \`NotificationDevice\` remains \`is_active=True\` for User A after logout/expiry. On a shared device, User A's push notifications (containing Arabic customer names, order numbers, and EGP amounts in \`title\`/\`body\`) can appear in the OS tray while logged out or before User B's token sync completes.\
      &#x20;  \- \*\*\`DEBUG=True\` Default in \`config/settings.py:32\` (Medium):\*\* If \`DEBUG\` is not explicitly set to \`False\` in PythonAnywhere's \`.env\`/WSGI config, database errors on \`/notifications/\` expose full stack traces and schema metadata inside the mobile WebView.\
      &#x20;  \- \*\*\`runtimeTemplate.ts:387\` Unauthenticated/CSRF-less Webhook Call (Low):\*\* Dead/redundant \`fetch(PUSH_WEBHOOK)\` in \`app-shell.js\` omits \`X-CSRFToken\` and \`credentials: 'include'\`.\
      \
      \---\
      \
      \## 10. Performance and Reliability Findings\
      \
      1\. \*\*Synchronous Push Dispatch in Request Cycle:\*\* \`FCMProvider.send_to_device()\` executes synchronous \`urllib.request.urlopen(..., timeout=10)\` inside \`transaction.on_commit\` on the request thread, adding 300–1,500 ms (or up to \`10s × N\` on FCM slowdowns) to Visit/Order save latency and holding worker threads while performing per-device SQLite writes.\
      2\. \*\*Redundant Indexes on \`notifications_notification\`:\*\* 11 indexes amplify every \`Notification\` insert by 11 B-tree writes and increase the surface area for SQLite index corruption. Dropping redundant single-column indexes covered by composite prefixes (\`recipient_id\`, \`dedupe_key\`) and changing \`notif_recip_created_idx\` / \`notif_recip_read_created_idx\` to include \`-id\` eliminates \`USE TEMP B-TREE FOR LAST TERM OF ORDER BY\`.\
      3\. \*\*Duplicate \`devices/register/\` Calls on Page Finishes:\*\* Every cold session / user switch triggers both Java \`syncTokenWithBackendAsync\` and JS \`ERPNotificationsClient\` registration POSTs within 50 ms.\
      4\. \*\*Polling Overhead:\*\* 16 active mobile WebViews + desktop tabs polling \`/api/v1/notifications/unread-count/\` every 45s works reliably on read-only paths when paused on \`document.hidden\`, though unread counts still scan \`notif_recip_read_created_idx\`.\
      \
      \---\
      \
      \## 11. Root Cause Assessment & Classification of All 14 Scenarios\
      \
      \### Overall Root Cause Summary\
      \- \*\*Confirmed Root Cause of \`/notifications/\` Database Error:\*\* SQLite secondary-index B-tree corruption (\`DatabaseError: database disk image is malformed\`, ghost entry \`id=506\` + \`Page 20725: never used\`) on \`notifications_notification\` indexes in \`WEA/db.sqlite3\`, while base-table data and \`notifications_notificationdevice\` remained intact.\
      \- \*\*Highly Likely Trigger of the SQLite Corruption:\*\* Non-atomic file copy / upload / git sync of \`db.sqlite3\` across PythonAnywhere NFS while WSGI workers were actively writing high-index-count \`Notification\`, \`SecurityAuditLog\`, and \`Visit\` records (potentially compounded by transient \`database is locked\` contention).\
      \
      \### Scenario-by-Scenario Classification (Prompt Section 12)\
      \
      \| # | Scenario | Classification | Evidence |\
      \|---|---|---|---|\
      \| 1 | Push notification sent via FCM while DB notification write failed | \*\*Confirmed (Capability) & Partial Contributor\*\* | \`\_dispatch_now\` isolates \`InAppDatabaseChannel\` from \`ExternalPushChannelAdapter\` (\`services.py:387-396\`); even if \`bulk_create\` fails (or returns \`pk=None\` on SQLite < 3.35), FCM still sends (\`671\` \`PushDeliveryAttempt\` rows with \`notification_id=NULL\`). |\
      \| 2 | Notification stored correctly, but notification list query fails | \*\*Confirmed (Primary Root Cause)\*\* | All \`610\` \`Notification\` base rows exist (\`id\` up to \`714\`), but scanning corrupted \`notifications_notification\` indexes across ghost entry \`506\` raises \`DatabaseError: database disk image is malformed\`. |\
      \| 3 | Notification route fails due to broken relation / deleted target object | \*\*Ruled out\*\* | \`notifications_inbox\` only joins \`actor\` (\`LEFT OUTER JOIN accounts_user\`), with \`0\` orphan \`recipient_id\`/\`actor_id\` rows; \`notification_open\` handles deleted target objects gracefully (\`views.py:165-167\`). |\
      \| 4 | Notification route fails due to null field / unexpected metadata format | \*\*Ruled out\*\* | Read-only scan of all \`610\` \`Notification.metadata\` values confirmed \`0\` malformed JSON rows and \`0\` null-field template crashes. |\
      \| 5 | Notification route fails due to scope/permission helper bug | \*\*Ruled out\*\* | \`notifications_inbox\` scopes strictly by \`recipient=request.user\` (\`views.py:93\`) without invoking \`ScopeResolutionService\` on list rendering. |\
      \| 6 | Notification route fails due to duplicate device tokens or user-device join | \*\*Ruled out (for query crash) / Confirmed (separate device bug)\*\* | \`device_token\` has \`unique=True\` and \`notifications_inbox\` does not join \`NotificationDevice\` onto \`Notification\` (\`user_devices\` is a separate 5-row query). Duplicate active tokens per user exist (\`user=95\`, \`user=1\`) without crashing the query. |\
      \| 7 | Notification route fails due to SQLite database lock (\`database is locked\`) | \*\*Possible (Secondary / Transient Contributor)\*\* | SQLite \`timeout=20\` mitigates short locks, but synchronous per-device writes in \`fcm_provider.py\` + dual \`devices/register/\` POSTs + live \`db.sqlite3\` file operations on PythonAnywhere NFS can cause transient lock errors alongside index corruption. |\
      \| 8 | Notification route fails due to unapplied migration or schema mismatch | \*\*Ruled out (in backup DB)\*\* | \`django_migrations\` confirms \`notifications\` \`0001\`–\`0004\` were all applied by \`2026-11-25\`. |\
      \| 9 | Notification route fails only when opened from mobile WebView | \*\*Ruled out (affects Web & Mobile equally, though surfaced on Mobile)\*\* | The SQLite index corruption is server-side in \`db.sqlite3\`; any browser or WebView hitting the affected index range/filter for \`User 1\` triggers \`DatabaseError\`, and WebView displays the raw 500 response. |\
      \| 10 | Notification route fails when tapped notification belongs to another account | \*\*Ruled out (gracefully handled)\*\* | \`notification_open\` (\`views.py:129-132\`) checks \`Notification.objects.filter(pk=pk, recipient=request.user).first()\` and redirects cleanly with a warning toast—never a DB error. (Moreover, push taps bypassed \`notification_open\` due to \`target_url\` priority.) |\
      \| 11 | Stale WebView session / cookie conflict after switching accounts | \*\*Confirmed (Auth/Push UX Bug, Not DB Error Cause)\*\* | \`\<a href="/logout/">\` races with async \`devices/unregister/\`, and \`NativePushManager\` calls \`deleteToken()\`, causing stale user-token bindings during account switches, though not a Django \`DatabaseError\`. |\
      \| 12 | Push token remains bound to previous user after logout/login on same phone | \*\*Confirmed (Secondary Security/UX Bug)\*\* | Verified in code (\`accounts/views.py:158\`, \`notifications_client.js:121\`) and in \`db.sqlite3\` (\`vivo V2440\` Devices #6 & #8 both \`is_active=1\`). |\
      \| 13 | App Builder injects an invalid notification route or malformed URL | \*\*Ruled out (for \`/notifications/\` error) / Confirmed (wrong priority)\*\* | App Builder injects valid internal URLs, but prioritizes \`target_url\` over \`open_url\` (\`nativePushTemplates.ts:522, 691\`), bypassing \`/notifications/\<pk>/open/\` on push taps. |\
      \| 14 | Recent changes in Visits, Contacts, Filters, or Account Types broke notification serialization | \*\*Ruled out (code-level) / Indirect Operational Link Only\*\* | None of yesterday's code commits (\`003b948\`–\`d404465\`) broke notification serialization or templates; however, repeatedly syncing binary \`db.sqlite3\` between local dev and live PythonAnywhere during yesterday's deployments is the \*\*highly likely\*\* operational cause of the SQLite index corruption. |\
      \
      \---\
      \
      \## 12. File-by-File Implementation Map\
      \
      \### Project 1 — WEA Django Backend (\`c:\D\Cooding\GENERAL\new\WEA\`)\
      \
      \| File | Current Behavior | Required Change | Risk & Compatibility |\
      \|---|---|---|---|\
      \| \`db.sqlite3\` (Local & PythonAnywhere Prod) + new management command \`notifications/management/commands/repair_sqlite_indexes.py\` | 11 indexes on \`notifications_notification\` (+ \`accounts_securityauditlog\`, \`notifications_pushdeliveryattempt\`, \`activities_visit\`) have corrupted B-trees (\`DatabaseError: database disk image is malformed\`). | Create a safe maintenance command (with \`--dry-run\` and automatic \`.backup\` snapshot via \`sqlite3.Connection.backup()\`) that runs \`PRAGMA integrity_check\`, executes \`REINDEX\`, and verifies \`PRAGMA integrity_check == 'ok'\`. Stop tracking live prod \`db.sqlite3\` via raw file copy while WSGI is active. | \*\*Zero schema change; preserves 100% of existing rows.\*\* Must pause/reload PythonAnywhere web app during prod repair. |\
      \| [notifications/channels.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/channels.py#L48-L98) | \`InAppDatabaseChannel\` calls \`Notification.objects.bulk_create(notifications)\`, leaving \`notif.pk = None\` on PythonAnywhere SQLite (< 3.35), which breaks \`open_url\` and \`PushDeliveryAttempt.notification_id\`. | When \`not connection.features.can_return_rows_from_bulk_insert\` (or for small recipient batches ≤ 50), save notifications individually inside \`transaction.atomic()\` (or re-fetch inserted PKs by \`(recipient_id, dedupe_key, created_at)\`) so \`notif.pk\` is \*\*always populated\*\* before \`ExternalPushChannelAdapter\` runs. | \*\*100% backward-compatible\*\* with deployed mobile apps; immediately restores \`notification_id\` and \`/notifications/\<pk>/open/\` in FCM payloads. |\
      \| [notifications/services.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/services.py#L495-L565) | \`register_device\` fast-path returns early without saving \`device_uid\` when \`existing.device_uid != clean_uid\`, leaving \`device_uid=''\` on all 16 devices. \`unregister_device\` only unregisters by exact \`device_token\`. | 1. Include \`existing.device_uid == clean_uid\` (when \`clean_uid\` is non-empty) in the fast-path equality check so \`device_uid\` is persisted. 2. Add \`unregister_user_devices_on_logout(user, token='', device_uid='')\` supporting token OR \`device_uid\` deactivation. | \*\*Safe & idempotent;\*\* fixes duplicate token cleanup without requiring a mobile app rebuild for JS-capable pages. |\
      \| [accounts/views.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/accounts/views.py#L155-L181) & [templates/layouts/base.html]\(file:///c:/D/Cooding/GENERAL/new/WEA/templates/layouts/base.html#L695-L718) & [static/js/notifications_client.js]\(file:///c:/D/Cooding/GENERAL/new/WEA/static/js/notifications_client.js#L116-L130) | Logout \`\<a href="/logout/">\` navigates immediately, destroying session before async \`fetch('/devices/unregister/')\` completes, and never passes \`device_token\`/\`device_uid\` to \`logout_view\`. | In \`notifications_client.js\`, append \`?device_token=...&device_uid=...\` (or submit POST form with hidden \`device_token\` & \`device_uid\`) to \`/logout/\` so \`logout_view\` synchronously deactivates the device \*\*before\*\* calling \`logout(request)\` — AND stop calling destructive \`AndroidPush.unregisterDevice()\` (\`deleteToken()\`) on normal account logout! | \*\*Fixes Case 3 account-switching race immediately from server/JS\*\* even on already-installed v1.0.1 APKs! |\
      \| [notifications/models.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/models.py#L61-L125) + new migration \`0005_optimize_notification_indexes.py\` | 11 overlapping indexes on \`Notification\`; composite indexes lack \`-id\`, causing \`USE TEMP B-TREE FOR LAST TERM OF ORDER BY\`. | Update composite indexes to \`('recipient', 'is_read', '-created_at', '-id')\` and \`('recipient', '-created_at', '-id')\`, and remove redundant single-column \`db_index=True\` where covered by composite prefix (\`dedupe_key\` / \`recipient\`). | Low risk standard Django index migration; speeds up \`/notifications/\` and halves index write amplification. |\
      \| [notifications/views.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/views.py#L86-L121) | Unhandled \`DatabaseError\` crashes \`/notifications/\` with HTTP 500 in WebView. | Add defensive \`DatabaseError\` logging (\`logger.exception\`) and graceful degraded fallback in \`notifications_inbox\` / \`api_notifications_summary\` so a transient SQLite lock never bricks the mobile UI. | Preserves API contracts in \`docs/API_REFERENCE.md\`. |\
      \| [notifications/fcm_provider.py]\(file:///c:/D/Cooding/GENERAL/new/WEA/notifications/fcm_provider.py#L420-L435) | Runs 2 separate DB writes (\`device.save()\` + \`PushDeliveryAttempt.create()\`) per device synchronously. | Batch device timestamp updates and \`PushDeliveryAttempt.objects.bulk_create()\` after the FCM send loop (1 short DB write block instead of \`2 × N\`), or offload to a background thread/queue if desired. | Reduces SQLite lock hold time by \~75% during multi-recipient events. |\
      \
      \### Project 2 — Mobile App Builder (\`c:\D\Cooding\GENERAL\new\app builder\`)\
      \
      \| File | Current Behavior | Required Change | Risk & Compatibility |\
      \|---|---|---|---|\
      \| [server/src/engine/nativePushTemplates.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/nativePushTemplates.ts) | 1. L522–525, L691–693 (Android) & L1168–1171 (iOS): Reads \`target_url\` before \`open_url\`, bypassing \`/notifications/\<pk>/open/\`.\<br>2. L326–392: \`syncTokenWithBackendAsync\` omits persistent \`device_uid\` and duplicates JS registration.\<br>3. L884–895: \`unregisterDevice()\` calls \`FirebaseMessaging.deleteToken()\`. | 1. Change deep-link priority to \`open_url\` -> \`target_url\` -> \`action_url\` -> \`"/notifications/"\` in Android & iOS.\<br>2. Generate & persist a native installation UUID (\`KEY_DEVICE_UID\` in \`SharedPreferences\` / \`UserDefaults\`), include \`device_uid\` in \`syncTokenWithBackendAsync\` & \`getDeviceMetadataJson()\`, and deduplicate against JS bridge registration.\<br>3. Make \`unregisterDevice()\` call backend \`/api/v1/notifications/devices/unregister/\` + clear \`KEY_LAST_SYNCED_SESSION\` \*\*without\*\* calling \`FirebaseMessaging.deleteToken()\`. | Requires rebuilding & distributing APK/AAB (\`v1.0.2\`) for native tap routing, though WEA server/JS fixes already mitigate registration/logout on \`v1.0.0\`/\`v1.0.1\`. |\
      \| [server/src/engine/runtimeTemplate.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/runtimeTemplate.ts#L387-L420) | \`app-shell.js\` posts unauthenticated/CSRF-less \`fetch(PUSH_WEBHOOK)\` and reads \`target_url\` before \`open_url\`. | Prioritize \`data.open_url || data.target_url || data.action_url\`; remove duplicate unauthenticated \`fetch(PUSH_WEBHOOK)\` from local shell HTML (let authenticated WebView/NativePushManager handle Django session-authenticated registration). | Clean, zero breaking changes. |\
      \| [server/src/engine/capacitorGenerator.ts]\(file:///c:/D/Cooding/GENERAL/new/app%20builder/server/src/engine/capacitorGenerator.ts#L1022-L1032) | \`AppWebViewClient\` only handles \`onReceivedError\` (network offline), leaving main-frame HTTP 500/502/504 unstyled. | Add \`onReceivedHttpError\` logging/diagnostics for main-frame \`>=500\` responses (without masking valid 401/403/404 Django pages) or keep branded retry banner. | Optional UX hardening for future APK builds. |\
      \
      \---\
      \
      \## 13. Recommended Fixes (Prioritized)\
      \
      \### Tier 1 — Immediate Safe Repair & Server-Side Stabilization (No Mobile Rebuild Needed)\
      1\. \*\*Repair Corrupted SQLite Indexes Safely (Local + PythonAnywhere Production):\*\*\
      &#x20;  \- Pause PythonAnywhere Web App (or run during quiet window), take a verified atomic SQLite backup using Python's \`sqlite3.Connection.backup()\` (never raw \`cp\`/\`scp\` on an active DB), run \`REINDEX;\` followed by \`PRAGMA integrity_check;\`, and reload the Web App. All 610 \`Notification\` rows and all ERP records are preserved 100%.\
      2\. \*\*Stop Raw Binary \`db.sqlite3\` Syncing Over Active WSGI Workers:\*\*\
      &#x20;  \- Document and enforce safe online backup (\`python -c "import sqlite3; ... src.backup(dst)"\`) before downloading/uploading \`db.sqlite3\` from/to PythonAnywhere.\
      3\. \*\*Fix \`bulk_create\` Missing PKs in \`InAppDatabaseChannel\` (\`WEA/notifications/channels.py\`):\*\*\
      &#x20;  \- Populate \`notif.pk\` reliably on PythonAnywhere SQLite (< 3.35) so \`open_url\` (\`/notifications/\<pk>/open/\`) and \`PushDeliveryAttempt.notification_id\` work immediately.\
      4\. \*\*Fix \`device_uid\` Fast-Path & Synchronous Logout Unregistration (\`WEA\`):\*\*\
      &#x20;  \- Update \`NotificationService.register_device()\` so \`device_uid\` from \`notifications_client.js\` is saved even when Java registered the token 50 ms earlier, activating automatic stale-token cleanup.\
      &#x20;  \- Pass \`device_token\` / \`device_uid\` directly into \`/logout/\` and remove the \`AndroidPush.unregisterDevice()\` (\`deleteToken()\`) call from \`notifications_client.js\` on logout so switching accounts on existing \`v1.0.0\`/\`v1.0.1\` APKs cleanly unbinds User A in Django without destroying the phone's FCM token for User B.\
      \
      \### Tier 2 — Short-Term Backend & App Builder Fixes (Next APK Release \`v1.0.2\`)\
      5\. \*\*Optimize \`Notification\` Indexes & Batch \`PushDeliveryAttempt\` Writes (\`WEA\`):\*\*\
      &#x20;  \- Add \`-id\` to \`notif_recip_created_idx\` and \`notif_recip_read_created_idx\`, drop redundant single-column indexes, and batch post-FCM DB writes.\
      6\. \*\*Fix Native Deep-Link Priority (\`open_url\` First) & Native \`device_uid\` (\`app builder\`):\*\*\
      &#x20;  \- Update \`NativePushTemplates\` (Android Java + iOS Swift) and \`RuntimeTemplate\` to resolve \`open_url\` before \`target_url\`, include persistent native \`device_uid\`, and avoid \`FirebaseMessaging.deleteToken()\` on logout; regenerate WEA Android project (\`v1.0.2\`).\
      \
      \### Tier 3 — Long-Term Architectural Improvements\
      7\. \*\*Migrate Production Database Off NFS SQLite to MySQL/PostgreSQL (or Offload Push I/O):\*\*\
      &#x20;  \- With 16+ mobile field reps actively logging GPS visits, orders, and notifications concurrently on PythonAnywhere's NFS-backed storage, migrating to PythonAnywhere MySQL/Postgres (or moving FCM HTTP calls out of the request thread) permanently eliminates SQLite file-locking and NFS file-copy corruption risks.\
      \
      \---\
      \
      \## 14. Testing Plan\
      \
      1\. \*\*SQLite Integrity & Repair Verification (\`WEA\`):\*\*\
      &#x20;  \- Run \`repair_sqlite_indexes --dry-run\` and \`--apply\` on a copy of the corrupted \`db.sqlite3\`; assert \`PRAGMA integrity_check\` returns \`ok\`, \`Notification.objects.count() == 610\`, and all previously crashing queries (\`User 1\` \`?module=sales\`, \`?page=4\`, full unread scan) succeed with 0 errors.\
      2\. \*\*Unit & Integration Tests (\`python manage.py test notifications accounts\`):\*\*\
      &#x20;  \- Test \`InAppDatabaseChannel\` + \`ExternalPushChannelAdapter\` when \`can_return_rows_from_bulk_insert = False\` (mocked): verify \`notif.pk\` is non-null, \`FCMProvider\` receives \`open_url == '/notifications/\<pk>/open/'\`, and \`PushDeliveryAttempt.notification_id == notif.pk\`.\
      &#x20;  \- Test \`register_device\` sequence: Java-style payload (\`device_uid=''\`) followed 50 ms later by JS-style payload (\`device_uid='wea_abc'\`): verify \`NotificationDevice.device_uid == 'wea_abc'\` and subsequent token rotation for \`(user, 'wea_abc')\` marks old token \`is_active=False, deactivated_reason='TOKEN_ROTATED_ON_DEVICE'\`.\
      3\. \*\*Multi-Account / Multi-Device Scenarios:\*\*\
      &#x20;  \- \*\*Same phone account switch (User A -> Logout -> User B):\*\* Verify \`GET/POST /logout/\` synchronously sets User A's \`NotificationDevice.is_active=False\` before session destruction, FCM token is preserved (not deleted), User B login binds \`NotificationDevice.user = User B\`, and events for User A do \*\*not\*\* push to Phone 1.\
      &#x20;  \- \*\*Same user on 2 phones (\`User 1\` on Device #1 & #4):\*\* Verify both receive pushes, and opening via \`open_url\` marks the notification read across both devices.\
      4\. \*\*App Builder Template Tests (\`app builder\`):\*\*\
      &#x20;  \- Verify generated \`NativePushManager.java\`, \`NativePushManager.swift\`, and \`app-shell.js\` prioritize \`open_url\` over \`target_url\`, include \`device_uid\`, and do not call \`deleteToken()\` on logout.\
      \
      \---\
      \
      \## 15. Missing Information (Remote Production Only)\
      \
      While the SQLite corruption in yesterday's/today's production backup (\`cd2c7a1\`) is \*\*100% confirmed\*\*, two remote PythonAnywhere items were not accessible from the local workspace and can be checked in 30 seconds before Phase 2 execution:\
      \
      1\. \*\*PythonAnywhere Error Log (\`/var/log/projecting.pythonanywhere.com.error.log\`):\*\* Confirm whether yesterday's traceback was exclusively \`sqlite3.DatabaseError: database disk image is malformed\` on \`/notifications/\`, or whether \`sqlite3.OperationalError: database is locked\` also appeared during peak mobile activity.\
      2\. \*\*Live PythonAnywhere SQLite Version & \`PRAGMA integrity_check\`:\*\* Run \`python -c "import sqlite3; print(sqlite3.sqlite_version)"\` and \`PRAGMA integrity_check(10)\` on \`/home/.../WEA/db.sqlite3\` on PythonAnywhere to confirm the live server file matches the backup in commit \`cd2c7a1\`.\
      \
      \---\
      \
      \## 16. Recommended Safe Implementation Order (Phase 2)\
      \
      1\. \*\*Step 1 (WEA Maintenance Tooling & Local DB Repair):\*\* Implement \`repair_sqlite_indexes\` management command (with verified \`.backup\` creation + \`REINDEX\` + integrity verification) and verify on local \`db.sqlite3\`.\
      2\. \*\*Step 2 (WEA Notification Channel & Device Lifecycle Fixes):\*\*\
      &#x20;  \- Fix \`InAppDatabaseChannel\` PK population on SQLite < 3.35 (\`notifications/channels.py\`).\
      &#x20;  \- Fix \`register_device\` \`device_uid\` persistence + synchronous \`/logout/\` device unbinding (\`notifications/services.py\`, \`accounts/views.py\`, \`static/js/notifications_client.js\`, \`templates/layouts/base.html\`) and stop calling \`AndroidPush.unregisterDevice()\` on web logout.\
      &#x20;  \- Batch post-send \`NotificationDevice\` / \`PushDeliveryAttempt\` writes (\`notifications/fcm_provider.py\`) and add defensive \`DatabaseError\` handling in \`notifications/views.py\`.\
      3\. \*\*Step 3 (WEA Index Optimization Migration):\*\* Add migration \`0005\` optimizing \`Notification\` composite indexes \`('recipient', 'is_read', '-created_at', '-id')\` and \`('recipient', '-created_at', '-id')\` while dropping redundant single-column indexes.\
      4\. \*\*Step 4 (WEA Automated Tests):\*\* Run full \`notifications\` and \`accounts\` test suites.\
      5\. \*\*Step 5 (App Builder Fixes):\*\* Update \`nativePushTemplates.ts\` and \`runtimeTemplate.ts\` (\`open_url\` priority, native \`device_uid\`, non-destructive logout), run App Builder TypeScript build/tests, and sync generated \`WEA\` project files (ready for optional APK \`v1.0.2\` build).\
      6\. \*\*Step 6 (Production PythonAnywhere Deployment Runbook):\*\* Deploy WEA code -> pause Web App -> run \`repair_sqlite_indexes --apply\` -> run \`migrate\` -> reload Web App -> verify \`/notifications/\` and push delivery.\

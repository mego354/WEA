# WEA ERP — Simple Deployment & Local DB Sync Guide

> **Two Simple Rules:**
> 1. **Code** goes **Local PC → GitHub → PythonAnywhere** (your live production data is **never** deleted or replaced).
> 2. **Database** goes **PythonAnywhere → Local PC** (your local DB is **never** uploaded to PythonAnywhere).

---

## Part 1 — Deploy Latest Code to PythonAnywhere

### Step 1: Push your code from Windows (PowerShell)
```powershell
cd C:\D\Cooding\GENERAL\new\WEA
git status --short
```
Make sure `.env` and `*.sqlite3` are **not** in the list, then commit and push:
```powershell
git add .
git commit -m "Update notifications and Cloudflare R2 storage"
git push origin main
```

### Step 2: Check `.env` on PythonAnywhere (IMPORTANT — First Time Only)
Open `/home/Projecting/WEA/.env` on PythonAnywhere and make sure these exist **before** deploying:
- `DJANGO_ENV=production`
- `DB_ENGINE=mysql`
- `MEDIA_STORAGE_MODE=r2_strict`
- `CLOUDFLARE_R2_ACCESS_KEY`, `CLOUDFLARE_R2_SECRET_KEY`, `CLOUDFLARE_R2_BUCKET_NAME`, `CLOUDFLARE_R2_ENDPOINT_URL`
- `FIREBASE_PROJECT_ID=wea-pharma-mobile`
- `FIREBASE_SERVICE_ACCOUNT_PATH=...` (path to your Firebase JSON key)

> **Why?** Production now requires Cloudflare R2 and refuses to start without the 4 R2 keys. Also rotate your PythonAnywhere MySQL password if you haven't already.

### Step 3: Run the Safe Deploy Script on PythonAnywhere (Bash)
Always invoke with `bash` (no `chmod +x` needed, so Git never complains about file-mode changes):
```bash
INSTALL_DEPS=1 bash /home/Projecting/WEA/scripts/pa_safe_deploy.sh
```
*(Note: The script ignores untracked files like uploaded `media/` attachments, so real production uploads are preserved and never block deployment.)*

This single script automatically:
1. Pulls the latest code from `main` (without touching `.env` or your database).
2. Creates and verifies a full MySQL backup in `/home/Projecting/backups/db/`.
3. Applies new database migrations safely (adds new columns only — keeps all existing data).
4. Collects static files and reloads the website.
5. Runs health checks (`db_check` and `db_deploy_check`).

### Step 4: Verify Safe Permission & Notification Sync (Automated by `pa_safe_deploy.sh`)
`pa_safe_deploy.sh` already runs the **non-destructive** `sync_permissions --no-audit` and `seed_notification_rules` commands automatically. If you ever need to run them manually:
```bash
cd /home/Projecting/WEA
/home/Projecting/.virtualenvs/myenv/bin/python manage.py sync_permissions --no-audit
/home/Projecting/.virtualenvs/myenv/bin/python manage.py seed_notification_rules
```
> **WARNING:** Never run `manage.py setup_permissions`, `manage.py migrate_to_canonical_roles`, `manage.py seed_notification_rules --overwrite`, `manage.py seed_activities`, `manage.py setup_egypt_areas`, or `manage.py cleanup_test_activities` on production — all are guarded when `DJANGO_ENV == 'production'` (even if `DEBUG=True`) to protect hosted Role Settings, custom roles, notification rules, and operational data.

### Step 5: Add the Push Retry Task (One-Time Setup in PythonAnywhere Tasks Tab)
Add a **Scheduled Task** (or Always-On Task with `--loop`) running:
```bash
/home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py process_push_queue
```

### Step 6: Quick Check
Open `https://projecting.pythonanywhere.com`:
- Log in and confirm your existing Customers, Sales, Purchases, Stock, and Vaults are intact.
- Open `/notifications/` and click **"إرسال إشعار تجريبي للهاتف"** to confirm mobile push works.

---

## Part 2 — Copy Production Database to Your Local PC

Your local PC already uses **MySQL (`wea_local`)**, just like PythonAnywhere — so syncing is just backup → download → restore.

### Step 1: Create a Backup on PythonAnywhere (Bash)
```bash
cd /home/Projecting/WEA
/home/Projecting/.virtualenvs/myenv/bin/python manage.py db_backup --label sync-to-local
ls -1t /home/Projecting/backups/db/mysql_sync-to-local_*.sql.gz | head -n 1
```
*(This is 100% read-only on your live database and does not stop the website.)*

### Step 2: Restore It Locally on Windows (PowerShell)

**Option A — If you have SSH/SCP enabled on PythonAnywhere:**
```powershell
cd C:\D\Cooding\GENERAL\new\WEA
$env:ALLOW_LOCAL_MEDIA_DEV = "1"
.\scripts\local_refresh_from_prod.ps1 -DownloadFromPA -SanitizePushTokens
```

**Option B — Download manually from PythonAnywhere Files tab:**
1. Download the latest `mysql_sync-to-local_YYYYMMDD_HHMMSS.sql.gz` (and its `.sha256` file) from `/home/Projecting/backups/db/` into `C:\D\Cooding\GENERAL\new\WEA\backups\db\`.
2. Run:
```powershell
cd C:\D\Cooding\GENERAL\new\WEA
$env:ALLOW_LOCAL_MEDIA_DEV = "1"
.\scripts\local_refresh_from_prod.ps1 -BackupFile "backups\db\mysql_sync-to-local_YYYYMMDD_HHMMSS.sql.gz" -SanitizePushTokens
```

What this script does automatically:
- Verifies you are restoring to **local** MySQL only (blocks production hosts).
- Backs up your current local DB first.
- Asks you to type `wea_local` to confirm.
- Deactivates all push tokens locally (`-SanitizePushTokens`) so local testing **never** notifies real employees.

> **Local `.env` Safety Check:** Make sure your local `.env` has `DJANGO_ENV=local`, `DB_HOST=127.0.0.1`, `ALLOW_LOCAL_MEDIA_DEV=1`, and **no** production R2 or Firebase keys.

---

## Part 3 — Check & Migrate Existing Media to Cloudflare R2 (Later, When Ready)

Run these **read-only** preview commands on PythonAnywhere first:
```bash
cd /home/Projecting/WEA
/home/Projecting/.virtualenvs/myenv/bin/python manage.py audit_r2_media
/home/Projecting/.virtualenvs/myenv/bin/python manage.py migrate_media_to_r2 --dry-run --verify
```
Only after reviewing the preview, upload missing local files to R2 (does **not** delete local files):
```bash
/home/Projecting/.virtualenvs/myenv/bin/python manage.py migrate_media_to_r2 --verify
```

---

## Part 4 — Emergency Rollback (PythonAnywhere Bash)

**If new code has a bug (database is fine):**
```bash
cd /home/Projecting/WEA
git log -n 5 --oneline
git checkout <PREVIOUS_GOOD_COMMIT>
/home/Projecting/.virtualenvs/myenv/bin/python manage.py collectstatic --noinput
touch /var/www/projecting_pythonanywhere_com_wsgi.py
```

**If a migration failed and you need to restore the pre-deploy backup:**
```bash
gunzip -c /home/Projecting/backups/db/<pre-deploy-file>.sql.gz | \
  mysql --default-character-set=utf8mb4 -h Projecting.mysql.pythonanywhere-services.com -u Projecting -p 'Projecting$WEA'
```

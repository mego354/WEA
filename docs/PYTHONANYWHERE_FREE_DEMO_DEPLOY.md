# PythonAnywhere Free Tier — Live Demo Showcase Deployment Guide

This guide deploys the **`demo/pythonanywhere-live-demo`** branch on a **PythonAnywhere Free Tier** account (`512 MB` total disk quota) using:
- **SQLite** (`demo_data/demo.sqlite3` — zero MySQL overhead, supports atomic zero-downtime resets!)
- **Commercial Arabic RTL Landing Page at `/`** (with self-hosted Cairo fonts, 16 real PNG screenshots, and 4 real MP4 walkthrough videos served directly via `/static/landing/`)
- **1-Click Demo Role Logins & Live Role Switcher** (6 synthetic `@demo.local` roles: SuperAdmin, Area Manager, Accountant, Field Rep GPS, Warehouse, HR)
- **One-Command / Automated Daily Reset Task** (`scripts/pa_reset_demo.sh` → `python manage.py reset_live_demo`)
- **Total Disk Footprint:** `~110 MB` used out of `512 MB` (`~400 MB` free headroom!)

---

## Step 0 — Wipe Everything on PythonAnywhere Before Deploying (Free 100% of 512 MB)

Open a **Bash Console** on PythonAnywhere and check what is currently using disk space:
```bash
du -sh ~/* ~/.[!.]* 2>/dev/null | sort -h
```

> **Warning:** The cleanup commands below permanently delete all previous code, virtualenvs, caches, and logs on that PythonAnywhere account.

```bash
# 1. Remove old projects, virtualenvs, pip/python caches, and local packages
rm -rf ~/app ~/WEA ~/erp-app ~/erp-demo ~/venv ~/.virtualenvs/* ~/.cache ~/.local/lib ~/.local/bin /tmp/* 2>/dev/null || true

# 2. Truncate old web log files if writable
truncate -s 0 /var/log/*pythonanywhere.com*.log 2>/dev/null || true

# 3. Verify you are back near 0 MB used out of 512 MB
du -sh ~
```

---

## Step 1 — Shallow Clone the Demo Branch (~30 MB Including Shallow `.git` for 1-Command Updates)

```bash
git clone --depth 1 --single-branch --branch demo/pythonanywhere-live-demo \
  https://github.com/mego354/WEA.git ~/erp-demo

cd ~/erp-demo
```

> Keeping shallow `.git/` (`--depth 1`) uses only ~12 MB and enables 1-command updates via `./scripts/pa_update_demo.sh`!

---

## Step 2 — Install Ultra-Lean Virtualenv (~80 MB, Fits 512 MB Easily)

```bash
python3.12 -m venv ~/venv
source ~/venv/bin/activate
pip install --no-cache-dir --upgrade pip
pip install --no-cache-dir -r requirements-pa-free.txt
rm -rf ~/.cache/pip
```

---

## Step 3 — Configure `~/erp-demo/.env` (SQLite + Demo Mode)

Generate a random secret key:
```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Copy `.env.demo.example` to `.env` and replace `<username>` and `DJANGO_SECRET_KEY`:
```bash
cp .env.demo.example .env
nano .env
```

Minimal verified `.env`:
```dotenv
DJANGO_ENV=demo
DEMO_MODE=1
DEBUG=False
DJANGO_SECRET_KEY=<paste-generated-secret-key>
DEMO_PASSWORD=<paste-private-demo-password>

ALLOWED_HOSTS=<username>.pythonanywhere.com
CSRF_TRUSTED_ORIGINS=https://<username>.pythonanywhere.com

DB_ENGINE=sqlite
SQLITE_DB_PATH=/home/<username>/erp-demo/demo_data/demo.sqlite3

MEDIA_STORAGE_MODE=local_protected
MEDIA_ROOT=/home/<username>/erp-demo/demo_data/media
STATIC_ROOT=/home/<username>/erp-demo/staticfiles

SESSION_COOKIE_SECURE=True
CSRF_COOKIE_SECURE=True
ENABLE_PUSH_NOTIFICATIONS=False
TIME_ZONE=Africa/Cairo
LANGUAGE_CODE=ar

# Optional: Forwarded client IP extraction (defaults to TRUST_X_FORWARDED_FOR=False in demo mode).
# Enable ONLY after verifying the live PythonAnywhere reverse-proxy hop count (not verified offline):
# TRUST_X_FORWARDED_FOR=True
# TRUSTED_PROXY_COUNT=<verified-hop-count>
```

> **Forwarded IP & Logging Notes:**
> - `TRUST_X_FORWARDED_FOR` intentionally defaults to `False` in `DJANGO_ENV=demo` (fail-safe against `X-Forwarded-For` spoofing). Enable it **only** after verifying the actual proxy hop count on the live PythonAnywhere host and setting `TRUSTED_PROXY_COUNT` accordingly.
> - File-based `RotatingFileHandler` logs are automatically disabled in both `production` and `demo` modes so multi-worker PythonAnywhere uWSGI logs safely to stderr/console without consuming the 512 MB disk quota.

---

## Step 4 — Build Initial SQLite Demo DB & Collect Static Files

```bash
cd ~/erp-demo
source ~/venv/bin/activate
chmod +x scripts/pa_reset_demo.sh scripts/pa_update_demo.sh

# Collect ERP static assets + Landing Page CSS/JS/Cairo fonts/16 PNGs/4 MP4s
python manage.py collectstatic --noinput

# Build clean privacy-verified SQLite demo database & synthetic company logo/thumbnails
# (Reads DEMO_PASSWORD from exported env or ~/erp-demo/.env; fails safely if unset)
python manage.py reset_live_demo --mode general --clean-caches

# Verify total disk footprint (should be ~110–120 MB / 512 MB)
du -sh ~/erp-demo ~/venv ~
```

---

## Step 5 — Configure PythonAnywhere **Web** Tab & WSGI

1. Open the **Web** tab → **Add a new web app** → **Manual configuration** → **Python 3.12**.
2. Set:
   - **Source code:** `/home/<username>/erp-demo`
   - **Working directory:** `/home/<username>/erp-demo`
   - **Virtualenv:** `/home/<username>/venv`
3. Under **Static files**, add these 3 exact mappings:
   - `/static/` → `/home/<username>/erp-demo/staticfiles` *(serves both ERP assets and `/static/landing/` CSS, JS, Cairo fonts, PNGs, and MP4 videos directly via Nginx!)*
   - `/media/branding/` → `/home/<username>/erp-demo/demo_data/media/branding`
   - `/media/products/thumbnails/` → `/home/<username>/erp-demo/demo_data/media/products/thumbnails`
4. Open the **WSGI configuration file** (`/var/www/<username>_pythonanywhere_com_wsgi.py`) and set:
   ```python
   import os
   import sys

   path = '/home/<username>/erp-demo'
   if path not in sys.path:
       sys.path.insert(0, path)

   os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings'

   from django.core.wsgi import get_wsgi_application
   application = get_wsgi_application()
   ```
5. Enable **Force HTTPS** and click **Reload `<username>.pythonanywhere.com`**.

---

## Step 6 — Set Up the Easy Daily Auto-Reset Task (1 Line!)

PythonAnywhere Free Tier includes **1 Daily Scheduled Task**. Go to the **Tasks** tab and schedule daily (e.g., `03:00 UTC`):

```bash
/home/<username>/erp-demo/scripts/pa_reset_demo.sh
```

What this task does automatically every day (with **zero downtime**):
1. Resolves `DEMO_PASSWORD` safely with strict priority (**exported environment variable** → **safely parsed `~/erp-demo/.env`** without shell execution → **fail-closed error** if missing; never silently reverts to any published default password).
2. Validates the canonical resolved `SQLITE_DB_PATH` (rejecting relative traversal `..`, symlinks pointing to protected paths, non-SQLite targets, and paths outside approved demo directories).
3. Builds a fresh SQLite DB in a temporary staging file, runs all migrations, seeds 90 days of 100% synthetic demo data (`0` privacy violations, `0` FCM devices), runs `PRAGMA integrity_check` + `VACUUM`.
4. Atomically swaps (`os.replace`) the fresh DB and synthetic media into `demo_data/`.
5. Touches your WSGI file to reload cleanly and prunes `~/.cache/pip`.

**Rotating the demo password:** Update `DEMO_PASSWORD` in `~/erp-demo/.env` (or export `DEMO_PASSWORD` in the scheduled task command line, which takes precedence over `.env`), then run `/home/<username>/erp-demo/scripts/pa_reset_demo.sh` manually or wait for the next daily reset. The password is never printed to command output or normal logs.

You can also run `/home/<username>/erp-demo/scripts/pa_reset_demo.sh` manually anytime in a Bash console to reset demo data in ~30 seconds!

---

## Step 7 — Pull Future Updates in 1 Command

Whenever new updates are pushed to `demo/pythonanywhere-live-demo`, just run ONE command in your PythonAnywhere Bash Console:

```bash
# Pull latest code + refresh static files + migrate + auto-reload web app:
~/erp-demo/scripts/pa_update_demo.sh

# Or pull latest code AND reset the demo SQLite database & logo:
~/erp-demo/scripts/pa_update_demo.sh --reset-data
```

It automatically keeps `.env` and `demo_data/` safe, skips `pip install` unless `requirements-pa-free.txt` changed, prunes shallow git objects to stay tiny under `512 MB`, and touches your WSGI file to reload cleanly!

---

## Live Visitor Experience & Tier 1 Security Guardrails (`SYS-07`)
- **`https://<username>.pythonanywhere.com/`** → Commercial Arabic RTL Landing Page with live EGP pricing, 5-step selector, 16 real screenshots, 4 MP4 videos, and top **1-Click Role Launcher Bar** with persistent `نسخة تجريبية` indicator.
- **`https://<username>.pythonanywhere.com/login/`** → Full 6-Role **1-Click Demo Login** cards (SuperAdmin, Area Manager, Accountant, Field Rep GPS, Warehouse Keeper [`warehouse_keeper`], HR Specialist [`hr_specialist`]) — public credentials are never displayed on `/login/`.
- **Inside the ERP (`/home/`, `/finance/statements/`, `/agenda/`, etc.)** → Persistent top **Demo Indicator & Role Switcher Bar** (`نسخة تجريبية`, snap-scrolling 6-role switcher, landing link, and CSRF-protected POST logout button). On mobile (`<1024px`), the Quick-Add `+` trigger sits cleanly in the top header bar so it never overlaps dashboard KPI cards.
- **Shared SQLite & Tier 1 Guardrails (`DemoSafetyMiddleware`):**
  - The public demo uses a **shared** SQLite database reset daily via `scripts/pa_reset_demo.sh` (**Tier 2 per-visitor database isolation is not implemented**; visitors sharing the same day may see each other's non-destructive operational tests until the daily reset).
  - When `DEMO_MODE=True`, `DemoSafetyMiddleware` enforces Tier 1 write guardrails independently of `is_superuser=True`:
    - Blocks `/admin/` mutations (Django Admin remains read-only with a persistent demo badge; `/admin/logout/` remains allowed).
    - Blocks user deletion, password resets, status toggles, location-bypass toggles (canonical & root alias), user settings mutations, and edits to seeded `@demo.local` / superuser accounts.
    - Blocks role deletion and edits to the 7 canonical system roles.
    - Blocks branding (`branding_settings` & `/home/settings/branding/`), storage (`r2_storage_settings`), and accounting settings (`accounting_settings`) mutations.
    - Blocks destructive accounting/treasury operations: fiscal period closing, fiscal year closing, COA account deletion/toggle, and vault settlement/deletion.
    - Blocks database backup creation (`backup_create_now`) and download (`backup_download`) across all HTTP methods.
    - Enforces a 2 MB demo upload cap (`DEMO_MAX_UPLOAD_SIZE_MB`) and blocks executable/script/archive/database/markup uploads (including `.php`, `.phtml`, `.svg`, `.svgz`, `.html`, `.xhtml`, `.js`, `.zip`, `.sqlite3`, etc.).
  - Ordinary interactive ERP workflows (sales orders, visits, collections, purchases, inventory transfers, contacts) remain fully testable.
- **How to test all 6 roles locally (isolated disposable SQLite):**
  ```bash
  DJANGO_ENV=demo DEMO_MODE=1 DB_ENGINE=sqlite SQLITE_DB_PATH=/tmp/test_demo.sqlite3 DEMO_PASSWORD='<choose-local-password>' python manage.py reset_live_demo
  DJANGO_ENV=demo DEMO_MODE=1 DB_ENGINE=sqlite SQLITE_DB_PATH=/tmp/test_demo.sqlite3 python manage.py runserver
  ```

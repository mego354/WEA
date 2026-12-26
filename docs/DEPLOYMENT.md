# Production Deployment Guide

Each purchasing company receives an **independent standalone installation** with its own database, media volume, domain, branding, and module package.

## 1. Supported Production Stack

- **OS:** Ubuntu 22.04 / 24.04 LTS (Docker Compose or systemd + Gunicorn + Nginx)
- **Runtime:** Python 3.12+ (`requirements.txt` pinned)
- **Database (Official v1.0):** **MySQL 8.0+** or **MariaDB 10.6+** (`utf8mb4`, `STRICT_TRANS_TABLES`)
  - *SQLite is supported strictly for local development, isolated demos, and automated tests.*
- **Media Storage:**
  - `STORAGE_BACKEND=local_protected` (recommended default for single-VPS deployments — zero third-party cloud storage required; files stored outside public web root and streamed via authenticated Django views)
  - `STORAGE_BACKEND=r2` (optional Cloudflare R2 / S3-compatible bucket)
- **Push Notifications:** Disabled by default (`ENABLE_PUSH_NOTIFICATIONS=0`); enable optionally by providing Firebase HTTP v1 credentials.

---

## 2. Quick Deployment via Docker Compose (Recommended)

### Step 1 — Configure Environment
```bash
cp .env.example .env
```
Set mandatory production values in `.env`:
- `DJANGO_ENV=production`
- `DEBUG=False`
- `SECRET_KEY=<64-char random secret>`
- `ALLOWED_HOSTS=erp.yourcompany.com`
- `CSRF_TRUSTED_ORIGINS=https://erp.yourcompany.com`
- `DB_ENGINE=mysql`, `DB_HOST=db`, `DB_PORT=3306`, `DB_NAME=erp_prod`, `DB_USER=erp_user`, `DB_PASSWORD=<strong-password>`
- `STORAGE_BACKEND=local_protected` (or `r2` + R2 credentials)
- Optional vendor-locked modules: `ENABLED_MODULES=complete_erp` (or comma-separated keys / package name)

### Step 2 — Start Services (`web`, `db`, `nginx`, `cron`)
```bash
docker compose up -d --build
```
The bundled `docker-compose.yml` provisions:
- `db`: MySQL 8.0 (`utf8mb4_unicode_ci`) with healthcheck and persistent volume
- `web`: Gunicorn WSGI app container (`Dockerfile` with bundled Cairo TTF fonts & compiled `static/css/app.min.css`)
- `nginx`: Reverse proxy serving `/static/` and proxying app traffic (never exposes `local_protected` media directly)
- `cron`: Scheduled sidecar running daily absence detection, orphan storage cleanup, and encrypted DB backups

### Step 3 — Clean-Slate Migrate & Bootstrap Company
```bash
docker compose exec web python manage.py migrate --noinput
docker compose exec web python manage.py collectstatic --noinput

# Provision company branding, commercial package, industry preset, and initial SuperAdmin
docker compose exec -e BOOTSTRAP_ADMIN_PASSWORD='ChangeMe!2026' web \
  python manage.py bootstrap_company \
    --name "اسم الشركة" \
    --short-name "CO" \
    --currency EGP \
    --currency-symbol "ج.م" \
    --primary-color "#0d9488" \
    --export-prefix "CO" \
    --country-code EG \
    --phone-country-code "+20" \
    --package complete_erp \
    --preset general_trading \
    --admin-username admin@yourcompany.com \
    --admin-email admin@yourcompany.com \
    --non-interactive
```

### Step 4 — Verify Production Readiness
```bash
docker compose exec web python manage.py db_deploy_check
docker compose exec web python manage.py check --deploy
```

---

## 3. Bare-Metal Ubuntu VPS Deployment (systemd + Nginx)

Reference templates live in `deploy/systemd/` and `deploy/nginx/`:
1. Install system packages: `python3.12-venv`, `default-libmysqlclient-dev`, `build-essential`, `pkg-config`, `nginx`, `mysql-server` (or `mariadb-server`).
2. Create isolated virtualenv, install `requirements.txt`, configure `.env`, and run `migrate`, `collectstatic`, `bootstrap_company`, and `db_deploy_check`.
3. Install `deploy/systemd/erp-web.service` (Gunicorn bound to `127.0.0.1:8000`) and `deploy/nginx/erp.conf` (TLS via Certbot/Let's Encrypt).
4. Configure daily cron jobs (`scripts/backup.sh` for MySQL/MariaDB dumps compatible with both `mysqldump` and `mariadb-dump`, plus `hr_detect_absences` and `cleanup_orphan_storage`).

---

## 4. Available Commercial Packages & Industry Presets

- **Packages (`--package`):** `crm_field_force`, `commercial_trading`, `complete_distribution`, `hr_finance`, `complete_erp` (or custom `--modules` with automatic dependency resolution).
- **Industry Presets (`--preset`):** `general_trading`, `fmcg_distribution`, `pharma_medical`, `services_b2b`.

---

## 5. Backups & Disaster Recovery

- Run `./scripts/backup.sh` daily (creates timestamped `.sql.gz` + SHA-256 checksum; compatible with both MySQL 8.0 and MariaDB 10.6+ without `--set-gtid-purged` failures).
- Back up `PROTECTED_MEDIA_ROOT` alongside the SQL dump when using `STORAGE_BACKEND=local_protected`.
- Always test restore on a disposable staging database before major upgrades (see [`UPGRADE_RUNBOOK.md`](UPGRADE_RUNBOOK.md)).

# Step-by-Step Production Deployment Guide

Each purchasing company receives an **independent standalone installation** with its own isolated database, media storage, domain, company branding, currency, and enabled module package.

---

## 1. Prerequisites & Supported Production Stack

- **Operating System:** Ubuntu 22.04 LTS or Ubuntu 24.04 LTS (64-bit)
- **Server Sizing Guide (No Per-User Licensing):**
  - Small (≤ 15 users / 1 branch): `2 vCPU`, `4 GB RAM`, `40 GB SSD`
  - Medium (16–50 users / 2–5 branches): `4 vCPU`, `8 GB RAM`, `80 GB SSD`
  - Large (50+ users / multi-governorate): `8 vCPU`, `16 GB RAM`, `160 GB SSD` + optional Cloudflare R2/S3
- **Runtime:** Python 3.12+ (pinned in `requirements.txt`)
- **Database (Official v1.0):** **MySQL 8.0+** or **MariaDB 10.6+** (`utf8mb4` / `utf8mb4_unicode_ci`, `STRICT_TRANS_TABLES`)
  - *SQLite is supported strictly for local development, isolated demos, and automated test suites.*
- **Media Storage:**
  - `STORAGE_BACKEND=local_protected` *(default for single-VPS installs — private files stored outside public web root and served only after Django RBAC + DataScope checks via Nginx `X-Accel-Redirect`)*
  - `STORAGE_BACKEND=r2` *(optional Cloudflare R2 / S3-compatible object storage)*
- **Push Notifications:** Disabled by default (`ENABLE_PUSH_NOTIFICATIONS=False`); optional Firebase HTTP v1 credentials may be configured later.

---

## 2. Option A — Docker Compose Deployment (Recommended)

`docker-compose.yml` provisions 4 coordinated services: `db` (MariaDB 10.11 `utf8mb4`), `app` (Gunicorn WSGI with bundled Cairo TTF fonts & compiled `static/css/app.min.css`), `nginx` (`deploy/nginx.conf`), and `cron` (scheduled attendance/meeting/push maintenance).

### Step 1 — Upload Release Archive & Prepare `.env`
```bash
mkdir -p /opt/erp-app && cd /opt/erp-app
# Extract your customer release archive (erp-crm-option-a-v1.0.0.tar.gz or option-b)
tar -xzf erp-crm-option-b-v1.0.0.tar.gz --strip-components=1

cp .env.example .env
# Generate a strong 64-character SECRET_KEY:
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

Edit `.env` and set mandatory production variables:
```dotenv
DJANGO_ENV=production
DEBUG=False
SECRET_KEY=<paste-generated-64-char-secret>
ALLOWED_HOSTS=erp.yourcompany.com
CSRF_TRUSTED_ORIGINS=https://erp.yourcompany.com

DB_ENGINE=mysql
DB_HOST=db
DB_PORT=3306
DB_NAME=erp_company_db
DB_USER=erp_app_user
DB_PASSWORD=<strong-db-password>
DB_ROOT_PASSWORD=<strong-root-password>

STORAGE_BACKEND=local_protected
TIME_ZONE=Africa/Cairo
ENABLE_PUSH_NOTIFICATIONS=False

# Optional: lock enabled modules from environment (overrides DB flags)
# ENABLED_MODULES=complete_erp
```

### Step 2 — Automated One-Command First-Time Deploy (Or Manual Steps Below)
```bash
chmod +x scripts/deploy.sh scripts/backup.sh scripts/upgrade_instance.sh

BOOTSTRAP_ADMIN_PASSWORD='ChangeMeNow!2026' ./scripts/deploy.sh \
  --name "اسم الشركة" \
  --short-name "الشركة" \
  --currency EGP \
  --currency-symbol "ج.م" \
  --primary-color "#0d9488" \
  --export-prefix "CO" \
  --country-code EG \
  --phone-country-code "+20" \
  --package complete_erp \
  --preset general_wholesale \
  --admin-username admin@yourcompany.com \
  --admin-email admin@yourcompany.com
```

### Manual Equivalent (Step-by-Step)
```bash
# 1. Build and start database + app containers
docker compose up -d --build db app

# 2. Apply clean-slate database migrations
docker compose exec -T app python manage.py migrate --noinput

# 3. Collect static assets into the shared static_data volume
docker compose exec -T app python manage.py collectstatic --noinput

# 4. Provision company profile, module package, industry preset & initial SuperAdmin
docker compose exec -T -e BOOTSTRAP_ADMIN_PASSWORD='ChangeMeNow!2026' app \
  python manage.py bootstrap_company \
    --name "اسم الشركة" \
    --short-name "الشركة" \
    --currency EGP \
    --currency-symbol "ج.م" \
    --primary-color "#0d9488" \
    --export-prefix "CO" \
    --country-code EG \
    --phone-country-code "+20" \
    --package complete_erp \
    --preset general_wholesale \
    --admin-username admin@yourcompany.com \
    --admin-email admin@yourcompany.com \
    --non-interactive

# 5. Start Nginx reverse proxy and background cron worker
docker compose up -d nginx cron

# 6. Verify production deployment health
docker compose exec -T app python manage.py db_deploy_check
docker compose exec -T app python manage.py check --deploy
curl -fsS http://127.0.0.1/healthz/
```

### Step 3 — Enable HTTPS (TLS / SSL)
Point your domain DNS `A` record (`erp.yourcompany.com`) to the VPS public IP, then terminate TLS using either:
- **Host Nginx + Certbot (Recommended):** Bind Docker `nginx` to `HTTP_PORT=127.0.0.1:8080` in `.env`, proxy `erp.yourcompany.com` from host Nginx to `http://127.0.0.1:8080`, and run:
  ```bash
  sudo apt install -y nginx certbot python3-certbot-nginx
  sudo certbot --nginx -d erp.yourcompany.com
  ```
- **Or Cloudflare Proxy (Full Strict):** Issue a Cloudflare Origin Certificate and mount it in `nginx` on port `443`.

---

## 3. Option B — Bare-Metal Ubuntu 22.04 / 24.04 VPS (systemd + Gunicorn + Nginx)

### Step 1 — Install System Dependencies
```bash
sudo apt update && sudo apt install -y \
  python3.12 python3.12-venv python3-dev build-essential pkg-config \
  default-libmysqlclient-dev mariadb-server nginx certbot python3-certbot-nginx
```

### Step 2 — Create Isolated Database & User
```bash
sudo mariadb -u root <<'SQL'
CREATE DATABASE erp_company_db CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'erp_app_user'@'127.0.0.1' IDENTIFIED BY 'REPLACE_WITH_STRONG_PASSWORD';
GRANT ALL PRIVILEGES ON erp_company_db.* TO 'erp_app_user'@'127.0.0.1';
FLUSH PRIVILEGES;
SQL
```

### Step 3 — Install Application & Python Virtualenv
```bash
sudo mkdir -p /opt/erp-app /var/www/erp/static /var/www/erp/media /var/backups/erp
sudo chown -R $USER:$USER /opt/erp-app /var/www/erp /var/backups/erp
cd /opt/erp-app
tar -xzf /path/to/erp-crm-option-b-v1.0.0.tar.gz --strip-components=1

python3.12 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

### Step 4 — Configure `.env`, Migrate & Bootstrap Company
Create `/opt/erp-app/.env` from `.env.example` (`DB_HOST=127.0.0.1`, `STATIC_ROOT=/var/www/erp/static`, `MEDIA_ROOT=/var/www/erp/media`, `STORAGE_BACKEND=local_protected`), then run:
```bash
source /opt/erp-app/.venv/bin/activate
python manage.py migrate --noinput
python manage.py collectstatic --noinput

BOOTSTRAP_ADMIN_PASSWORD='ChangeMeNow!2026' python manage.py bootstrap_company \
  --name "اسم الشركة" \
  --short-name "الشركة" \
  --currency EGP --currency-symbol "ج.م" \
  --package complete_erp --preset general_wholesale \
  --admin-username admin@yourcompany.com \
  --admin-email admin@yourcompany.com \
  --non-interactive

python manage.py db_deploy_check
python manage.py check --deploy
```

### Step 5 — Configure systemd Service (`/etc/systemd/system/erp-web.service`)
```ini
[Unit]
Description=Commercial ERP & Field CRM Gunicorn Service
After=network.target mariadb.service

[Service]
User=www-data
Group=www-data
WorkingDirectory=/opt/erp-app
EnvironmentFile=/opt/erp-app/.env
ExecStart=/opt/erp-app/.venv/bin/gunicorn config.wsgi:application \
  --bind 127.0.0.1:8000 --workers 3 --timeout 120 --max-requests 1000 --max-requests-jitter 100
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```
Enable and start:
```bash
sudo chown -R www-data:www-data /var/www/erp /opt/erp-app/logs
sudo systemctl daemon-reload
sudo systemctl enable --now erp-web
sudo systemctl status erp-web --no-pager
```

### Step 6 — Configure Nginx + SSL
Copy `deploy/nginx.conf` to `/etc/nginx/sites-available/erp.conf`, update `server app:8000;` → `server 127.0.0.1:8000;`, `server_name erp.yourcompany.com;`, and `/var/www/static/` → `/var/www/erp/static/` (and `/var/www/media/` → `/var/www/erp/media/`):
```bash
sudo ln -sf /etc/nginx/sites-available/erp.conf /etc/nginx/sites-enabled/erp.conf
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d erp.yourcompany.com
```

### Step 7 — Schedule Daily Maintenance & Backups (`crontab -e`)
```cron
# Every 15 minutes: attendance absence detection & meeting attendance finalization
*/15 * * * * cd /opt/erp-app && /opt/erp-app/.venv/bin/python manage.py hr_detect_absences >> /var/log/erp-cron.log 2>&1
*/15 * * * * cd /opt/erp-app && /opt/erp-app/.venv/bin/python manage.py finalize_meeting_attendance >> /var/log/erp-cron.log 2>&1

# Daily at 02:30 AM: encrypted/checksummed DB backup + orphan storage cleanup
30 2 * * * cd /opt/erp-app && /opt/erp-app/scripts/backup.sh >> /var/log/erp-backup.log 2>&1
0 3 * * * cd /opt/erp-app && /opt/erp-app/.venv/bin/python manage.py cleanup_r2_storage --apply >> /var/log/erp-cron.log 2>&1
```

---

## 4. Available Commercial Packages & Industry Presets (`bootstrap_company`)

- **Commercial Packages (`--package`):**
  - `crm_field_force` — Core + Contacts + Field Visits/GPS + Reports
  - `hr_finance` — Core + HR/Payroll + Treasury + Accounting GL
  - `commercial_trading` — Core + Contacts + Catalog + Inventory + Sales + Purchases + Treasury + Reports
  - `complete_distribution` — Commercial Trading + Field Visits/GPS + Accounting GL
  - `complete_erp` — All 12 modules enabled
  - *(Or pass custom `--modules contacts,sales,accounting` — required dependencies are resolved automatically.)*
- **Industry Presets (`--preset`):**
  - `general_wholesale` — General wholesale & commercial distribution
  - `pharma_distribution` — Pharmaceutical & medical supplies distribution (`enable_pharma_fields=True`, FEFO enabled)
  - `retail_trading` — General retail & multi-warehouse trading
  - `b2b_services` — Field sales & B2B services

---

## 5. Deploying the Standalone Marketing Landing Page (`marketing/landing-page/`)

The commercial marketing site under `marketing/landing-page/` is 100% static HTML/CSS/JS with self-hosted Cairo fonts and zero backend dependencies:

1. Open `marketing/landing-page/config.js` and update `brandName`, `brandShortName`, `whatsappNumber`, `contactEmail`, and your live EGP pricing figures (or set `pricing.enabled = false` for quote-only mode).
2. Deploy the `marketing/landing-page/` folder directly to any static host:
   - **Cloudflare Pages / Netlify / Vercel:** Set publish directory to `marketing/landing-page` (build command: none).
   - **Nginx VPS:** Copy `marketing/landing-page/*` to `/var/www/landing/` and serve with standard `try_files $uri $uri/ /index.html;` + `certbot --nginx`.

---

## 6. Building Clean-Room Customer Releases (Option A & Option B)

Always package customer deliveries using the clean-room release builder (strips `.git/`, `marketing/`, internal docs, and enforces zero-leak verification):
```bash
# Option A — Deployed / vendor-managed bundle
python scripts/build_customer_release.py --mode option-a --version 1.0.0 --output dist/

# Option B — Clean-room full commercial source code delivery (includes full test suite & docs)
python scripts/build_customer_release.py --mode option-b --version 1.0.0 --output dist/
```

---

## 7. Backups, Disaster Recovery & Safe Upgrades

- **Daily Backups:** `./scripts/backup.sh` creates timestamped `.sql.gz` dumps + `.sha256` checksums compatible with both MySQL 8.0 (`mysqldump`) and MariaDB 10.6+ (`mariadb-dump`). Always back up `MEDIA_ROOT` alongside the SQL dump when using `STORAGE_BACKEND=local_protected`.
- **Zero-Data-Loss Upgrades:** Follow [`UPGRADE_RUNBOOK.md`](UPGRADE_RUNBOOK.md) using `./scripts/upgrade_instance.sh` (backup → `migrate` → `sync_permissions` → additive `seed_notification_rules` → `collectstatic` → `db_deploy_check`).

# WEA Pharma ERP — Database Handling, Backup & Recovery Guide

This is the single practical guide for running, backing up, transferring, deploying, and recovering the WEA Pharma ERP database across **Windows local development** and **PythonAnywhere production**.

---

## 1. Local vs Production Database Architecture

| Setting | Local Development (Windows) | Production (PythonAnywhere) |
|---|---|---|
| `DJANGO_ENV` | `local` | `production` |
| `DB_ENGINE` | `mysql` (default) or `sqlite` | `mysql` (SQLite is blocked in production) |
| `DB_HOST` | `127.0.0.1` | `Projecting.mysql.pythonanywhere-services.com` |
| `DB_PORT` | `3306` | `3306` |
| `DB_NAME` | `wea_local` | `Projecting$WEA` |
| `DB_USER` | `wea_local` | `Projecting` |
| `DEBUG` | `True` (default) | `False` (default; temporary `True` logs a security warning, HTTPS/cookie security stays active) |
| Credentials file | `.env` (git-ignored) | `/home/Projecting/WEA/.env` (`chmod 600`, git-ignored) |
| Backups folder | `backups/db/` (git-ignored) | `/home/Projecting/backups/db/` (`chmod 700`) |
| Driver | `mysqlclient` (`MySQLdb`) | `mysqlclient` (`MySQLdb`) |

**Built-in Safety Guards:**
- Local (`DJANGO_ENV=local`) refuses to connect to `*.pythonanywhere-services.com`.
- Production (`DJANGO_ENV=production`) refuses `DB_ENGINE=sqlite` and wildcard `ALLOWED_HOSTS=*`.
- `db_restore` is hard-blocked outside `DJANGO_ENV=local` and `127.0.0.1`/`localhost`.

---

## 2. How to Identify the Active Database

Run this safe, read-only command at any time (never prints passwords):

```powershell
python manage.py db_status
```

---

## 3. Installing & Running Local MySQL (Windows)

1. Ensure MySQL Server (8.0 or 9.0) is running:
   ```powershell
   Get-Service MySQL*
   # If stopped: Start-Service MySQL80 (or MySQL90)
   ```
2. Install Python dependencies (includes prebuilt `mysqlclient` wheel for Python 3.12/3.13 Win64):
   ```powershell
   pip install -r requirements.txt
   ```
   *Troubleshooting Windows `mysqlclient`:* On Python 3.12/3.13 64-bit, `pip install mysqlclient` downloads a prebuilt `.whl` automatically. If `pip` tries to build from source, upgrade pip first (`python -m pip install --upgrade pip wheel`).
3. Copy `.env.local.example` to `.env` and fill in your local `DB_PASSWORD` (never commit `.env`):
   ```powershell
   Copy-Item .env.local.example .env
   ```
4. Verify connection and health:
   ```powershell
   python manage.py db_status
   python manage.py db_check
   ```

---

## 4. Switching Between MySQL and SQLite

- **Run with Local MySQL** (default when `.env` has `DB_ENGINE=mysql`):
  ```powershell
  python manage.py runserver
  ```
- **Run temporarily with SQLite** (without editing `.env`):
  ```powershell
  $env:DB_ENGINE = "sqlite"
  python manage.py db_status
  python manage.py runserver
  # Return to MySQL:
  Remove-Item Env:DB_ENGINE
  ```
- **Use a specific SQLite file**:
  ```powershell
  $env:DB_ENGINE = "sqlite"
  $env:SQLITE_DB_PATH = "backups\db\exported.sqlite3"
  python manage.py db_status
  ```

---

## 5. Backing Up Local Data

One-command local backup (works for whichever engine is active):

```powershell
.\scripts\local_backup.ps1
# Or with a custom label:
.\scripts\local_backup.ps1 -Label before-refactor
# Or directly via Django:
python manage.py db_backup --label manual
```

List and verify backups:

```powershell
python manage.py db_backup_list
python manage.py db_verify_backup --latest
```

---

## 6. Downloading & Restoring Production Data Locally

1. On **PythonAnywhere Bash**, create a fresh backup (or use the latest daily backup in `/home/Projecting/backups/db/`):
   ```bash
   cd /home/Projecting/WEA
   python manage.py db_backup --label manual
   ```
2. On **Windows PowerShell**, download + verify + restore into `wea_local` safely (automatically backs up `wea_local` first and asks confirmation):
   ```powershell
   # Download latest from PythonAnywhere via SSH/SCP and restore:
   .\scripts\local_refresh_from_prod.ps1 -DownloadFromPA -SanitizePushTokens

   # Or restore an already-downloaded .sql.gz file:
   .\scripts\local_refresh_from_prod.ps1 -BackupFile "backups\db\mysql_daily_YYYYMMDD_HHMMSS.sql.gz" -SanitizePushTokens
   ```
   *(Pass `-SanitizePushTokens` to deactivate FCM push tokens locally so local tests never send notifications to real field reps.)*

---

## 7. Moving Data Between SQLite and MySQL (One Command)

### SQLite → MySQL
```powershell
# 1. Safe dry-run preview (writes nothing)
python manage.py db_transfer --from sqlite --to mysql

# 2. Apply into empty local MySQL (or add --overwrite-target --confirm wea_local)
python manage.py db_transfer --from sqlite --to mysql --apply --overwrite-target --confirm wea_local

# 3. Apply any MySQL-only migrations and verify
python manage.py migrate
python manage.py db_check
```

### MySQL → SQLite
```powershell
# 1. Safe dry-run preview
python manage.py db_transfer --from mysql --to sqlite --sqlite-path backups\db\wea_export.sqlite3

# 2. Export all MySQL data into a portable SQLite database
python manage.py db_transfer --from mysql --to sqlite --sqlite-path backups\db\wea_export.sqlite3 --apply
```

### Verify 100% Parity Across Engines
```powershell
# Save snapshot from active DB
python manage.py db_check --save-snapshot backups\db\snap_a.json
# Switch engine and compare against snapshot
$env:DB_ENGINE = "sqlite"
$env:SQLITE_DB_PATH = "backups\db\wea_export.sqlite3"
python manage.py db_compare backups\db\snap_a.json
Remove-Item Env:DB_ENGINE, Env:SQLITE_DB_PATH
```

---

## 8. PythonAnywhere Production Setup & Safe Deployment

### One-Time PythonAnywhere Setup
1. In PythonAnywhere **Databases** tab, ensure `Projecting$WEA` exists on `Projecting.mysql.pythonanywhere-services.com`, and convert its default charset from `utf8mb3` to `utf8mb4`:
   ```bash
   mysql -h Projecting.mysql.pythonanywhere-services.com -u Projecting -p -e \
     "ALTER DATABASE \`Projecting\$WEA\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
   ```
2. In PythonAnywhere Bash, install `mysqlclient`:
   ```bash
   workon wea   # or activate your virtualenv
   pip install -r requirements.txt
   ```
3. Copy `.env.production.example` to `/home/Projecting/WEA/.env` (`chmod 600`) **only on a fresh server** (NEVER overwrite an existing `.env` containing live Firebase/R2 secrets!) and replace every `CHANGE_ME_*` placeholder (`DJANGO_SECRET_KEY`, `DB_PASSWORD`, `CLOUDFLARE_R2_*`, and `FIREBASE_SERVICE_ACCOUNT_PATH`). Keep single quotes around `'Projecting$WEA'` (and around `DB_PASSWORD` if it contains `$` or special characters) so Bash `source .env` does not expand them:
   ```bash
   # Fresh server only — never overwrite an existing .env
   cp -n .env.production.example .env && chmod 600 .env
   ```
4. Invoke helper scripts via `bash` (avoid `chmod +x` on tracked scripts so Git does not report file-mode changes):
   ```bash
   bash /home/Projecting/WEA/scripts/pa_safe_deploy.sh
   ```
5. Configure **Scheduled Tasks** in PythonAnywhere Dashboard (paid account):
   - **Daily Backup + Retention Cleanup** (e.g., `01:00 UTC` / `03:00 Cairo`):
     ```bash
     bash /home/Projecting/WEA/scripts/pa_daily_backup.sh
     ```

### Deploying Code Updates Safely
Always deploy via the safe deploy script (see [`docs/PRODUCTION_DEPLOYMENT_AND_LOCAL_DB_SYNC.md`](PRODUCTION_DEPLOYMENT_AND_LOCAL_DB_SYNC.md) for the authoritative step-by-step runbook):

```bash
bash /home/Projecting/WEA/scripts/pa_safe_deploy.sh
# If requirements.txt changed:
INSTALL_DEPS=1 bash /home/Projecting/WEA/scripts/pa_safe_deploy.sh
```

---

## 9. Backup Retention & Cleanup

Default retention keeps:
- **7 daily** backups
- **4 weekly** backups
- **3 monthly** backups
- **5 pre-deploy** backups
- **30 days** for any `migration` / `release` backup, plus all `preflight` baselines
- **Never** deletes the last valid backup.

Preview and run manual cleanup:

```powershell
# Dry-run preview (deletes nothing)
python manage.py db_backup_clean

# Apply cleanup
python manage.py db_backup_clean --apply --confirm CLEAN
```

---

## 10. Emergency Recovery Recipes

### A. Local database is broken
```powershell
.\scripts\local_refresh_from_prod.ps1 -BackupFile "backups\db\<verified_backup>.sql.gz"
```

### B. Application update broke production (database is fine)
Do **NOT** restore the database (you would lose new transactions). Revert code only:
```bash
cd /home/Projecting/WEA
git checkout <previous-good-commit-sha>
touch /var/www/projecting_pythonanywhere_com_wsgi.py
```

### C. Migration failed mid-way on production
1. Do **NOT** run `migrate --fake`.
2. Inspect the exact error and `python manage.py showmigrations`.
3. Put the site in maintenance / pause traffic, then restore the `pre-deploy` backup created immediately before `migrate`:
   ```bash
   # Verify backup first
   python manage.py db_verify_backup /home/Projecting/backups/db/<pre-deploy-file>.sql.gz
   # Restore explicitly (prompts for MySQL password safely, never on CLI)
   gunzip -c /home/Projecting/backups/db/<pre-deploy-file>.sql.gz | \
     mysql --default-character-set=utf8mb4 -h Projecting.mysql.pythonanywhere-services.com -u Projecting -p 'Projecting$WEA'
   ```
4. Checkout the previous working Git commit and reload the web app.

### D. Accidental deletion of specific records
1. Do **NOT** overwrite live production with an older full backup.
2. Restore the latest pre-incident backup into your **local** MySQL (`wea_local`), inspect the missing rows, and re-insert ONLY the affected records via a targeted script/ORM operation.

---

## 11. Where Backups Live & What Must NEVER Be Committed to Git

| Location | Stored Here |
|---|---|
| **PythonAnywhere (`/home/Projecting/backups/db/`)** | Production `.sql.gz` backups + `.sha256` checksums + cron/deploy logs |
| **Local PC (`backups/db/`, git-ignored)** | Local working backups, preflight SQLite archive, downloaded prod backups |
| **GitHub** | Application code, migrations, tests, scripts, documentation **ONLY** |

**NEVER commit to Git:**
- `.env` or `env.txt` or `.my.cnf`
- `db.sqlite3` or any `*.sqlite3`
- Any `*.sql`, `*.sql.gz`, `*.sha256`
- Any passwords, API keys, or Firebase/R2 secrets

---

## 12. Quick Command Reference

| Command | Purpose |
|---|---|
| `python manage.py db_status` | Show active environment, engine, host, DB, size (no passwords) |
| `python manage.py db_check` | Verify health, charset, `STRICT_TRANS_TABLES`, migrations & ERP totals |
| `python manage.py db_backup --label <name>` | Create & verify consistent MySQL `.sql.gz` or SQLite backup |
| `python manage.py db_backup_list` | List backups with size, engine, label, SHA-256 status |
| `python manage.py db_verify_backup --latest` | Verify gzip/SQLite integrity, SHA-256, and dump completion |
| `python manage.py db_backup_clean` | Preview retention cleanup (add `--apply --confirm CLEAN` to delete) |
| `python manage.py db_restore <file> --confirm <db>` | Restore verified backup into **local** DB only |
| `python manage.py db_transfer --from A --to B` | Dry-run (or `--apply`) verified SQLite ↔ MySQL transfer |
| `python manage.py db_compare <snap.json>` | Compare active DB row counts & financial totals against a snapshot |
| `python manage.py db_migration_check` | Show pending migrations & check for ungenerated model changes |
| `python manage.py db_deploy_check` | Run production readiness & security checks |

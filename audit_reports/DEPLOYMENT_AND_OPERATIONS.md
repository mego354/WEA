# Deployment, Operations & Production Reliability Audit

**Project:** WEA Pharma ERP (`c:\D\Cooding\GENERAL\new\WEA`)  
**Audit Mode:** Read-Only Analysis (Zero deployments, zero production changes, secrets redacted)  
**Audit Date:** 2026-12-05

---

## 1. Executive Summary

WEA Pharma ERP has thoughtful operational guardrails in `config/settings.py` (blocking SQLite in production, blocking local MySQL host crossover to PythonAnywhere, blocking local media fallback in production, setting `CONN_MAX_AGE=240` + `CONN_HEALTH_CHECKS=True`) and dedicated deployment/backup scripts (`scripts/pa_safe_deploy.sh`, `scripts/pa_daily_backup.sh`, `master_data/db_ops/`).

However, this audit uncovered **1 CRITICAL** security/ops exposure and **9 HIGH/MEDIUM/LOW** production reliability findings:

- **`OPS-01` (CRITICAL):** Live production credentials (`DJANGO_SECRET_KEY`, PythonAnywhere MySQL `DB_PASSWORD`, and Cloudflare R2 Access/Secret keys) are committed and tracked in Git inside `.env.production.example` and `.env.local.example`.
- **`OPS-02` (HIGH):** `RotatingFileHandler` (`config/settings.py:329-338`) is not multiprocess-safe under PythonAnywhere's multi-worker uWSGI, risking log corruption and rollover crashes.
- **`OPS-03` (HIGH):** `staticfiles/` (135 files) and `media/` (86 files) are tracked in Git, breaking `pa_safe_deploy.sh` clean-tree checks.
- **`OPS-04` (HIGH):** `_IS_TEST_RUN = 'test' in _sys.argv` (`config/settings.py:239`) crashes any production management command whose arguments include the token `test` (e.g., `db_backup --label test`).

---

## 2. Detailed Deployment & Operations Findings

### [OPS-01] Live Production Secrets Committed and Tracked in Git (`.env.production.example` & `.env.local.example`)
- **Severity:** CRITICAL | **Confidence:** CONFIRMED
- **Location:** `.env.production.example:28, 40, 57-61`; `.env.local.example:41-45`; `.gitignore:60-61`
- **Actual Evidence:** `git ls-files .env*` confirms both `.env.production.example` and `.env.local.example` are tracked in Git (explicitly whitelisted via `!.env.*.example`).
  - `.env.production.example` contains real credentials (redacted here): `DJANGO_SECRET_KEY='Guk3...<REDACTED>'`, `DB_PASSWORD='WEAd...<REDACTED>'`, `CLOUDFLARE_R2_ACCESS_KEY=344f0dd1...<REDACTED>`, `CLOUDFLARE_R2_SECRET_KEY=6a11d42d...<REDACTED>`, plus R2 endpoint URL and custom domain.
  - `.env.local.example:41-45` ships the exact same live Cloudflare R2 Access Key & Secret Key.
- **Why It Matters:** Anyone with repo/Git history access has full read/write/delete control of the production Cloudflare R2 bucket, production MySQL password, and Django session/CSRF signing key. Developers copying `.env.local.example` also accidentally point local development at the live production R2 bucket.
- **Affected Modules / Workflows:** Production MySQL, Production Cloudflare R2, Django sessions/CSRF, all local developer setups.
- **Expected Impact:** Complete compromise of production storage and database if the repository or a clone is exposed.
- **Recommended Solution:**
  1. **Immediately rotate** production `DJANGO_SECRET_KEY`, PythonAnywhere MySQL password, and Cloudflare R2 API token pair.
  2. Replace all real values in `.env.production.example` and `.env.local.example` with `CHANGE_ME_*` placeholders (and leave R2 keys blank in `.env.local.example`).
  3. Purge leaked secrets from Git history (`git filter-repo`) if the repository is shared or hosted on a remote.
- **Production Access Needed:** **YES** (PythonAnywhere `.env`, MySQL password rotation, Cloudflare R2 token rotation, WSGI reload).
- **Verification:** `git grep` for rotated key prefixes returns 0 matches; old R2 token returns HTTP 403; `python manage.py db_deploy_check` passes with new credentials.

---

### [OPS-02] `RotatingFileHandler` Race Condition Under Multi-Worker WSGI
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `config/settings.py:329-338`
- **Actual Evidence:** Configures `logging.handlers.RotatingFileHandler` (`logs/django.log`, 5 MB × 5) for all environments including `IS_PRODUCTION`.
- **Why It Matters:** Python's `RotatingFileHandler` is **not multiprocess-safe**. Under multi-worker uWSGI (PythonAnywhere) or Gunicorn, concurrent workers rolling over `django.log` at 5 MB cause interleaved/lost log entries, `FileNotFoundError`/`PermissionError`, and orphaned file descriptors.
- **Affected Modules / Workflows:** Production logging & incident diagnostics.
- **Expected Impact:** Lost production error logs and intermittent logging exceptions during rollover.
- **Recommended Solution:** When `IS_PRODUCTION` is True, log to `console` (`stderr`, which PythonAnywhere uWSGI safely captures and rotates in `/var/log/projecting.pythonanywhere.com.error.log` / `.server.log`), or use `WatchedFileHandler` with OS `logrotate`. Keep `RotatingFileHandler` for local single-process dev only.
- **Production Access Needed:** Yes (deploy + WSGI reload).
- **Verification:** Confirm `LOGGING['root']['handlers'] == ['console']` in production and verify log output in PythonAnywhere error/server logs.

---

### [OPS-03] `staticfiles/` (135 Files) and `media/` (86 Files) Tracked in Git Break Clean Deployments
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `.gitignore:1-109`; `scripts/pa_safe_deploy.sh:41`; `docs/DEPLOYMENT_CHECKLIST.md:26`
- **Actual Evidence:** `git ls-files staticfiles/` = 135 files; `git ls-files media/` = 86 files. Running `collectstatic` on PythonAnywhere dirties the Git working tree, tripping `pa_safe_deploy.sh:41` (`git status --porcelain --untracked-files=no`) unless operators manually run `git checkout -- staticfiles/`.
- **Why It Matters:** Fragile deploys, static asset merge conflicts, repo bloat, and risk of committing private customer attachments.
- **Affected Modules / Workflows:** PythonAnywhere deployment (`pa_safe_deploy.sh`), Git source control.
- **Recommended Solution:** Add `staticfiles/` and `media/` to `.gitignore` and untrack them via `git rm -r --cached staticfiles media` (after backing up prod `/home/Projecting/WEA/media/` and confirming `audit_r2_media` shows 0 local-only DB references).
- **Production Access Needed:** Yes (pre-pull backup & `audit_r2_media` check on PythonAnywhere).
- **Verification:** `git ls-files staticfiles/ media/` returns 0; `pa_safe_deploy.sh` completes cleanly without manual `git checkout -- staticfiles/`.

---

### [OPS-04] Fragile `_IS_TEST_RUN = 'test' in _sys.argv` Crashes Production Commands Containing `"test"`
- **Severity:** HIGH | **Confidence:** CONFIRMED
- **Location:** `config/settings.py:239, 253-261`
- **Actual Evidence:** Any command with `'test'` anywhere in `sys.argv` (e.g., `python manage.py db_backup --label test`) sets `_IS_TEST_RUN = True`, forces `MEDIA_STORAGE_MODE = 'local_dev'`, and immediately crashes Django startup in production with `RuntimeError("SAFETY BLOCK: MEDIA_STORAGE_MODE='local_dev' is forbidden in production.")`.
- **Why It Matters:** Unexpected operational crashes on harmless CLI arguments.
- **Affected Modules / Workflows:** All Django management commands in production.
- **Recommended Solution:** Check the subcommand position explicitly: `_IS_TEST_RUN = len(_sys.argv) >= 2 and _sys.argv[1] == 'test'` (or use a dedicated `config/test_settings.py`), and explicitly block running `manage.py test` when `IS_PRODUCTION` is True.
- **Production Access Needed:** No (standard deploy).
- **Verification:** Run `python manage.py db_backup --label test` (dry-run/test) with `DJANGO_ENV=production` and confirm `_IS_TEST_RUN` is `False`.

---

### [OPS-05] `db_deploy_check` Skips Live R2 Connectivity Check & `check --deploy`
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `master_data/management/commands/db_deploy_check.py:71-86, 103-104`
- **Actual Evidence:** Checks only boolean `R2_ENABLED` and backend string name — never calls `default_storage.check_connection()` (already implemented in `master_data/storage.py:87-93`). Line 104 runs `call_command('check')` instead of `call_command('check', deploy=is_prod)`.
- **Why It Matters:** Revoked/expired R2 tokens or wrong bucket names pass `db_deploy_check` silently until users encounter upload failures.
- **Recommended Solution:** Invoke `default_storage.check_connection()` inside `db_deploy_check` when `R2_ENABLED` is True, and run `check --deploy` in production mode.
- **Production Access Needed:** No.
- **Verification:** Point `CLOUDFLARE_R2_BUCKET_NAME` to an invalid bucket locally and confirm `db_deploy_check` exits non-zero.

---

### [OPS-06] Missing Lightweight HTTP Health Check Endpoint (`/healthz/`)
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `config/urls.py:20-80`; `scripts/pa_safe_deploy.sh:74`
- **Actual Evidence:** No `/healthz/` endpoint exists; `pa_safe_deploy.sh` touches the WSGI file at line 74 without verifying via HTTP that reloaded WSGI workers boot cleanly and connect to MySQL.
- **Recommended Solution:** Add `/healthz/` (unauthenticated, runs `SELECT 1`, returns `{"status": "ok"}` with zero secrets/version metadata) and add a post-reload `curl -fsS` smoke check to `pa_safe_deploy.sh`.
- **Production Access Needed:** No.
- **Verification:** `curl -fsS https://projecting.pythonanywhere.com/healthz/` returns HTTP 200.

---

### [OPS-07] Single-Location Backups, Optional SHA-256 Verification & Incomplete Local Restore Cleanup
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `scripts/pa_daily_backup.sh:11, 37-43`; `master_data/db_ops/backup.py:206-214, 415-423`
- **Actual Evidence:** (1) Daily backups live solely on PythonAnywhere local disk (`/home/Projecting/backups/db`) with no off-site copy; (2) `verify_backup()` skips checksum check if `.sha256` sidecar is missing (`sha256_ok=None`, `ok=True`); (3) `restore_local_backup()` does not drop orphan tables not present in the dump.
- **Recommended Solution:** Add optional off-site upload of backups to a separate private R2 backup bucket (dedicated write-only token); add `--require-sha256` (default True in ops scripts); drop/recreate local schema cleanly before MySQL restore.
- **Production Access Needed:** Yes (for off-site backup bucket & scheduled task).
- **Verification:** Delete `.sha256` sidecar on a test backup and assert `db_verify_backup --require-sha256` fails.

---

### [OPS-08] `pa_safe_deploy.sh` Reloads WSGI Before Running Checks & Omits Idempotent Seed Commands
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `scripts/pa_safe_deploy.sh:66-83`
- **Actual Evidence:** Runs `touch "${WSGI_FILE}"` (line 74) *before* `db_check` and `db_deploy_check` (lines 81-82), and omits idempotent `setup_permissions` and `seed_notification_rules` (leaving them as manual checklist items).
- **Recommended Solution:** Run `db_check` + `db_deploy_check` *before* `touch "${WSGI_FILE}"`, add idempotent `setup_permissions` & `seed_notification_rules` after `migrate`, and curl `/healthz/` *after* reload.
- **Production Access Needed:** Yes (executed on PythonAnywhere).
- **Verification:** Run `bash scripts/pa_safe_deploy.sh` and inspect `deploy_history.log`.

---

### [OPS-09] Unpinned `google-auth` & Security-Lagging Dependencies in `requirements.txt`
- **Severity:** MEDIUM | **Confidence:** CONFIRMED
- **Location:** `requirements.txt:5, 20, 44, 47`
- **Actual Evidence:** `google-auth>=2.35.0` is unpinned (floating upper bound); `Django==4.2.13`, `Pillow==10.4.0`, and `gunicorn==21.2.0` trail newer security patch releases in their branches.
- **Recommended Solution:** Pin `google-auth==<exact_version>`, upgrade `Django` to latest `4.2.x` LTS patch, upgrade `Pillow` and `gunicorn`, and validate with `pip-audit` + full test suite.
- **Production Access Needed:** Yes (when installing updated dependencies on PythonAnywhere).
- **Verification:** `pip check`, `pip-audit`, and `python manage.py test`.

---

### [OPS-10] MySQL `sql_mode` Overwrite & Stale `config/wsgi.py` Docstring
- **Severity:** LOW | **Confidence:** CONFIRMED
- **Location:** `config/settings.py:180`; `config/wsgi.py:7`
- **Actual Evidence:** `init_command: "SET sql_mode='STRICT_TRANS_TABLES'"` clears MySQL 8 defaults (`NO_ENGINE_SUBSTITUTION`, `ERROR_FOR_DIVISION_BY_ZERO`, `NO_ZERO_DATE`, `NO_ZERO_IN_DATE`). `config/wsgi.py:7` references Django `5.0` docs while `requirements.txt` uses `4.2.13`.
- **Recommended Solution:** Expand `sql_mode` to `'STRICT_TRANS_TABLES,NO_ENGINE_SUBSTITUTION,ERROR_FOR_DIVISION_BY_ZERO,NO_ZERO_DATE,NO_ZERO_IN_DATE'` (after testing against full suite on MySQL) and update `wsgi.py` docstring to `4.2`.
- **Production Access Needed:** No.

---

## 3. Production Items Unavailable Locally (Read-Only Commands for Operator)

To complete verification of the live PythonAnywhere environment without modifying any data, run these **100% read-only** commands on PythonAnywhere:

```bash
cd /home/Projecting/WEA && source ~/.virtualenvs/myenv/bin/activate
python manage.py db_status
python manage.py db_deploy_check
python manage.py audit_r2_media
ls -lh /home/Projecting/backups/db/ | tail -n 15
```

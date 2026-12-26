# Zero-Data-Loss Upgrade Runbook

Use this runbook when upgrading an existing live company installation to a newer release of the ERP/CRM platform.

> [!IMPORTANT]
> Never run `setup_permissions --force` or destructive resets on a populated customer database. All upgrade commands below are strictly **additive and non-destructive** — preserving customer roles, custom permissions, DataScope rules, branding, settings, and historical records.

---

## 1. Pre-Upgrade Checklist

1. Confirm target release archive passed `scripts/verify_clean_release.py`.
2. Verify current system health before touching files:
   ```bash
   python manage.py db_deploy_check
   ```
3. Take a verified, checksummed database + protected-media backup:
   ```bash
   ./scripts/backup.sh
   ```
4. Verify the backup file is non-empty and its `.sha256` checksum matches.

---

## 2. Standard Automated Upgrade (`scripts/upgrade_instance.sh`)

Run the bundled upgrade script on the deployment host (or inside the web container):

```bash
./scripts/upgrade_instance.sh
```

The script executes the following steps in strict fail-fast order:
1. **Pre-upgrade backup** via `scripts/backup.sh` (aborts immediately if backup fails).
2. **Dependency sync:** `pip install -r requirements.txt` (or rebuilt Docker image).
3. **Database migrations:** `python manage.py migrate --noinput` (strictly additive schema/data migrations).
4. **Non-destructive permission sync:** `python manage.py sync_permissions` (registers new permission codenames & labels without modifying existing customer roles or DataScope).
5. **Additive notification rules:** `python manage.py seed_notification_rules` (inserts newly added notification events only; preserves existing customer toggles).
6. **Static assets:** `python manage.py collectstatic --noinput` (serves pre-compiled `static/css/app.min.css` and self-hosted fonts/vendor libraries).
7. **Post-upgrade health check:** `python manage.py db_deploy_check` and `python manage.py check --deploy`.
8. **Graceful reload:** Restart Gunicorn / Docker web service (`systemctl restart erp-web` or `docker compose up -d web`).

---

## 3. Post-Upgrade Smoke Verification

- Log in as a SuperAdmin and verify `/home/` renders with existing company logo, primary color, and currency symbol intact.
- Confirm `/settings/roles/` shows existing custom roles and DataScope rules unchanged.
- Confirm `/finance/statements/` and `/reports/` export a clean PDF and Excel file with the company's configured `export_prefix`.
- Check application logs (`logs/django.log` or `docker compose logs web --tail=100`) for zero errors.

---

## 4. Rollback Procedure

If an unexpected issue occurs after upgrade:
1. Stop the web service and cron worker.
2. Restore the pre-upgrade code release / previous Docker image tag.
3. Restore the verified pre-upgrade `.sql.gz` backup onto the database.
4. Restart the web service and run `python manage.py db_deploy_check`.

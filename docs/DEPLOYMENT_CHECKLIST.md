# WEA ERP — Quick Deployment Checklist

Use this short checklist every time you deploy or sync your local database.

---

## A. Deploy New Code (Keeps All Live Data)

### 1. On Windows (PowerShell)
- [ ] Check files: `git status --short` (make sure `.env` and `*.sqlite3` are NOT listed).
- [ ] Commit & push:
  ```powershell
  git add .
  git commit -m "Your change summary"
  git push origin main
  ```

### 2. On PythonAnywhere (Bash)
- [ ] First-time check: verify `.env` has all 4 `CLOUDFLARE_R2_*` keys, `MEDIA_STORAGE_MODE=r2_strict`, and `FIREBASE_SERVICE_ACCOUNT_PATH`.
- [ ] Run safe deploy with `bash` (no `chmod` needed; ignores untracked `media/` uploads; pulls code, backs up MySQL, migrates, collects static, reloads site):
  ```bash
  git pull --ff-only origin main
  ```
  ```bash
  sed -i 's/\r$//' /home/Projecting/WEA/.env
  git checkout -- staticfiles/
  INSTALL_DEPS=1 bash /home/Projecting/WEA/scripts/pa_safe_deploy.sh
  ```
- [ ] Sync missing permission definitions & notification rules safely (already run automatically inside `pa_safe_deploy.sh`; **NEVER** run `setup_permissions` on production as it resets customized Role Settings and deactivates custom roles):
  ```bash
  /home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py sync_permissions --no-audit
  /home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py seed_notification_rules
  ```

### 3. Quick Verify
- [ ] Open `https://projecting.pythonanywhere.com` → login → check Sales, Purchases, Stock, Vaults, HR, Accounting, User Detail HR Profile link, and `/notifications/`.
- [ ] Confirm `db_deploy_check` printed `Deployment check PASSED` and `auto_post_operational_entries=OFF (safe default)`.
- [ ] Confirm PythonAnywhere Scheduled Task is configured for `cd /home/Projecting/WEA && /home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py finalize_meeting_attendance`.

---

## B. Copy Production DB → Local PC (Whenever You Want Fresh Local Data)

### 1. On PythonAnywhere (Bash)
- [ ] Create backup:
  ```bash
  /home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py db_backup --label sync-to-local
  /home/Projecting/.virtualenvs/myenv/bin/python /home/Projecting/WEA/manage.py db_backup_list
  ls -lh /home/Projecting/backups/db/ /home/Projecting/WEA/backups/db/ 2>/dev/null
  ```

### 2. On Windows (PowerShell)
- [ ] Download `.sql.gz` + `.sha256` into `backups\db\` (or use `-DownloadFromPA` if SSH is enabled).
- [ ] Restore locally (safe — never touches production, disables push tokens locally):
  ```powershell
  $env:ALLOW_LOCAL_MEDIA_DEV = "1"
  .\scripts\local_refresh_from_prod.ps1 -BackupFile "backups\db\<filename>.sql.gz" -SanitizePushTokens
  ```
- [ ] Confirm local `.env` uses `DJANGO_ENV=local`, `DB_HOST=127.0.0.1`, and `ALLOW_LOCAL_MEDIA_DEV=1`.


<!-- python -c "import gzip, shutil, hashlib, pathlib; p = pathlib.Path(r'backups\db\<filename>.sql.gz'); raw = p.read_bytes(); gz_bytes = gzip.compress(raw, compresslevel=6); p.write_bytes(gz_bytes); pathlib.Path(str(p)+'.sha256').write_text(f'{hashlib.sha256(gz_bytes).hexdigest()}  {p.name}\n'); print('Re-compressed OK:', len(gz_bytes), 'bytes')"
$env:ALLOW_LOCAL_MEDIA_DEV = "1"
.\scripts\local_refresh_from_prod.ps1 -BackupFile "backups\db\<filename>.sql.gz" -SanitizePushTokens -->
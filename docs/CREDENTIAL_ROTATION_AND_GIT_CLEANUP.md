# Credential Rotation & Safe Git History Cleanup Checklist (`OPS-01` / `OPS-03`)

**Status:** Tracked `.env.production.example` and `.env.local.example` have been scrubbed of all real credentials.  
**IMPORTANT:** Removing secrets from the current working tree does **NOT** invalidate credentials that were already committed in Git history. Complete all rotation steps below in production.

---

## 1. Mandatory Production Credential Rotation Checklist (Operator Action Required)

| # | Credential | Where to Rotate | Impact & Post-Rotation Verification |
|---|---|---|---|
| 1 | **`DJANGO_SECRET_KEY`** | Generate a new 50+ char key (`python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"`), update `/home/Projecting/WEA/.env`, reload PythonAnywhere WSGI | Existing user sessions and CSRF tokens will be invalidated (users simply log in again). Verify login works on `https://projecting.pythonanywhere.com/auth/login/`. |
| 2 | **PythonAnywhere MySQL `DB_PASSWORD`** | Change MySQL password in PythonAnywhere Databases tab, update `DB_PASSWORD` in `/home/Projecting/WEA/.env`, reload WSGI | Run `python manage.py db_status` and `python manage.py db_deploy_check` on PythonAnywhere. |
| 3 | **Cloudflare R2 `CLOUDFLARE_R2_ACCESS_KEY` & `CLOUDFLARE_R2_SECRET_KEY`** | Create a new R2 API token (Object Read & Write scoped strictly to bucket `wea`), update `/home/Projecting/WEA/.env`, reload WSGI, verify `python manage.py audit_r2_media`, **then revoke the old R2 token** in Cloudflare Dashboard | Confirm old R2 token returns `403 Forbidden` and new token passes `audit_r2_media` + presigned URL download. |

---

## 2. Coordinated Git History Cleanup Plan (Manual Operator Step)

Do **not** run history rewriting until all collaborators have pushed/paused work and a fresh full backup clone exists.

```bash
# 1. Create a mirror backup clone first
git clone --mirror <REPO_URL> wea-mirror-backup.git

# 2. Install git-filter-repo (if not installed) and replace leaked secrets in history
# Create a local expressions file (NEVER commit it) containing literal secret -> REDACTED replacements:
#   literal:<OLD_SECRET_KEY>==>REDACTED_SECRET_KEY
#   literal:<OLD_DB_PASSWORD>==>REDACTED_DB_PASSWORD
#   literal:<OLD_R2_ACCESS_KEY>==>REDACTED_R2_ACCESS_KEY
#   literal:<OLD_R2_SECRET_KEY>==>REDACTED_R2_SECRET_KEY
git filter-repo --replace-text secrets-to-redact.txt

# 3. Optional (separate coordinated step): purge historical binary bloat from media/ & staticfiles/
#    ONLY AFTER verifying production media backup & audit_r2_media == 0 local-only files!
# git filter-repo --invert-paths --path staticfiles/ --path media/

# 4. Force-push rewritten refs and instruct all collaborators to re-clone fresh
git push --force --all
git push --force --tags
```

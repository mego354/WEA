#!/usr/bin/env bash
# WEA Pharma ERP — Safe Production Deployment Helper for PythonAnywhere
# NEVER replaces production DB with local data; NEVER auto-restores DB on failure.

set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/home/Projecting/WEA}"
VENV_PYTHON="${VENV_PYTHON:-/home/Projecting/.virtualenvs/myenv/bin/python}"
BACKUP_DIR="${DB_BACKUP_DIR:-/home/Projecting/backups/db}"
WSGI_FILE="${WSGI_FILE:-/var/www/projecting_pythonanywhere_com_wsgi.py}"
DEPLOY_LOG="${BACKUP_DIR}/deploy_history.log"

mkdir -p "${BACKUP_DIR}"
chmod 700 "${BACKUP_DIR}"

if [ ! -x "${VENV_PYTHON}" ]; then
  if [ -x "/home/Projecting/.virtualenvs/myenv/bin/python" ]; then
    VENV_PYTHON="/home/Projecting/.virtualenvs/myenv/bin/python"
  else
    VENV_PYTHON="$(command -v python3)"
  fi
fi

cd "${PROJECT_DIR}"

if [ -f "${PROJECT_DIR}/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "${PROJECT_DIR}/.env"
  set +a
fi

if [ "${DJANGO_ENV:-}" != "production" ]; then
  echo "SAFETY BLOCK: DJANGO_ENV must be 'production' (got '${DJANGO_ENV:-unset}'). Aborting." >&2
  exit 1
fi

echo "=== 1. Verifying Git branch and clean tracked working tree ==="
CURRENT_BRANCH="$(git rev-parse --abbrev-ref HEAD)"
echo "Branch: ${CURRENT_BRANCH}"
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "ERROR: Tracked files have uncommitted changes. Commit, stash, or reset them before deploying." >&2
  git status -s --untracked-files=no
  exit 1
fi

PREV_SHA="$(git rev-parse --short HEAD)"
echo "=== 2. Pulling latest code from origin/${CURRENT_BRANCH} ==="
git pull --ff-only origin "${CURRENT_BRANCH}"
NEW_SHA="$(git rev-parse --short HEAD)"
echo "Updated Git SHA: ${PREV_SHA} -> ${NEW_SHA}"

echo "=== 3. Checking dependencies (optional: set INSTALL_DEPS=1 to run pip) ==="
if [ "${INSTALL_DEPS:-0}" = "1" ]; then
  "${VENV_PYTHON}" -m pip install --no-cache-dir -r requirements.txt
fi

echo "=== 4. Previewing pending migrations ==="
"${VENV_PYTHON}" manage.py db_migration_check

echo "=== 5. Creating verified pre-deployment production backup ==="
"${VENV_PYTHON}" manage.py db_backup --label pre-deploy --output-dir "${BACKUP_DIR}"
"${VENV_PYTHON}" manage.py db_verify_backup --latest --dir "${BACKUP_DIR}"
chmod 600 "${BACKUP_DIR}"/mysql_*.sql.gz "${BACKUP_DIR}"/mysql_*.sha256 2>/dev/null || true

echo "=== 6. Applying migrations ==="
"${VENV_PYTHON}" manage.py migrate --noinput

echo "=== 6b. Safely syncing missing permission definitions (non-destructive) ==="
"${VENV_PYTHON}" manage.py sync_permissions --no-audit
"${VENV_PYTHON}" manage.py seed_notification_rules

echo "=== 7. Collecting static files (clean rebuild excluding JS test specs) ==="
"${VENV_PYTHON}" manage.py collectstatic --noinput --clear --ignore=js/tests/*

echo "=== 8. Reloading PythonAnywhere web app ==="
if [ -f "${WSGI_FILE}" ]; then
  touch "${WSGI_FILE}"
  echo "Touched WSGI file: ${WSGI_FILE}"
else
  echo "NOTE: WSGI file not found at ${WSGI_FILE}; click Reload in the PythonAnywhere Web tab."
fi

echo "=== 9. Running post-deployment health & ERP checks ==="
"${VENV_PYTHON}" manage.py db_check
"${VENV_PYTHON}" manage.py db_deploy_check

echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] DEPLOY OK branch=${CURRENT_BRANCH} sha=${PREV_SHA}->${NEW_SHA}" >> "${DEPLOY_LOG}"
echo "=== DEPLOYMENT COMPLETE (${PREV_SHA} -> ${NEW_SHA}) ==="

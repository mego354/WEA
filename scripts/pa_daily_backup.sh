#!/usr/bin/env bash
# WEA Pharma ERP — PythonAnywhere Scheduled Daily Backup & Retention Cleanup
# Configure in PythonAnywhere Scheduled Tasks (paid account):
#   Command: /home/Projecting/WEA/scripts/pa_daily_backup.sh
# Ensure /home/Projecting/WEA/.env exists with DJANGO_ENV=production and DB_* credentials (chmod 600).

set -euo pipefail

PROJECT_DIR="${PROJECT_DIR:-/home/Projecting/WEA}"
VENV_PYTHON="${VENV_PYTHON:-/home/Projecting/.virtualenvs/myenv/bin/python}"
BACKUP_DIR="${DB_BACKUP_DIR:-/home/Projecting/backups/db}"
LOG_FILE="${BACKUP_DIR}/backup_cron.log"

mkdir -p "${BACKUP_DIR}"
chmod 700 "${BACKUP_DIR}"

if [ ! -x "${VENV_PYTHON}" ]; then
  VENV_PYTHON="$(command -v python3)"
fi

cd "${PROJECT_DIR}"

# Load .env explicitly (PythonAnywhere Scheduled Tasks do NOT inherit WSGI env vars)
if [ -f "${PROJECT_DIR}/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "${PROJECT_DIR}/.env"
  set +a
fi

export DJANGO_ENV="${DJANGO_ENV:-production}"
export DB_BACKUP_DIR="${BACKUP_DIR}"

{
  echo "============================================================"
  echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] Starting scheduled backup"
  "${VENV_PYTHON}" manage.py db_backup --label daily --output-dir "${BACKUP_DIR}"
  "${VENV_PYTHON}" manage.py db_verify_backup --latest --dir "${BACKUP_DIR}"
  "${VENV_PYTHON}" manage.py db_backup_clean --dir "${BACKUP_DIR}" \
    --keep-daily 7 --keep-weekly 4 --keep-monthly 3 --keep-pre-deploy 5 --min-release-days 30 \
    --apply --confirm CLEAN
  chmod 600 "${BACKUP_DIR}"/mysql_*.sql.gz "${BACKUP_DIR}"/mysql_*.sha256 2>/dev/null || true
  echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] Scheduled backup & retention completed OK"
} >> "${LOG_FILE}" 2>&1

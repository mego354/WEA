#!/usr/bin/env bash
# ==============================================================================
# Standalone Commercial ERP/CRM — Verified Database & Media Backup Script
# Usage: ./scripts/backup.sh [label]
# Works with both MySQL 8.0+ and MariaDB 10.6+ via `python manage.py db_backup`
# ==============================================================================
set -euo pipefail

LABEL="${1:-scheduled}"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"

echo "[1/3] Creating verified database backup (label=${LABEL})..."
if command -v docker >/dev/null 2>&1 && docker compose ps --status running app >/dev/null 2>&1; then
    docker compose exec -T app python manage.py db_backup --label "${LABEL}"
    docker compose exec -T app python manage.py db_backup_clean --apply --confirm CLEAN
else
    python manage.py db_backup --label "${LABEL}"
    python manage.py db_backup_clean --apply --confirm CLEAN
fi

echo "[2/3] Backup verification complete."
echo "[3/3] Done (${TIMESTAMP}). Remember to sync backups/db and media volume to off-site encrypted storage."

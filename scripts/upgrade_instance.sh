#!/usr/bin/env bash
# ==============================================================================
# Standalone Commercial ERP/CRM — Safe Zero-Data-Loss Upgrade Script
# Preserves all customer data, roles, DataScope rules, notification rules, and branding.
# ==============================================================================
set -euo pipefail

echo "[1/6] Creating mandatory pre-upgrade database backup..."
docker compose exec -T app python manage.py db_backup --label pre-upgrade

echo "[2/6] Rebuilding application image..."
docker compose build app cron

echo "[3/6] Applying additive migrations..."
docker compose run --rm app python manage.py migrate --noinput

echo "[4/6] Synchronizing new permission definitions non-destructively..."
docker compose run --rm app python manage.py sync_permissions --no-audit
docker compose run --rm app python manage.py seed_notification_rules

echo "[5/6] Collecting updated static assets..."
docker compose run --rm app python manage.py collectstatic --noinput

echo "[6/6] Restarting services and running deployment check..."
docker compose up -d app nginx cron
docker compose exec -T app python manage.py db_deploy_check

echo "Upgrade completed successfully."

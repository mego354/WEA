#!/usr/bin/env bash
# ==============================================================================
# Standalone Commercial ERP/CRM — First-Time Deployment Script (Docker Compose)
# Usage:
#   1. Copy .env.example to .env and configure DB/hosts/secrets
#   2. ./scripts/deploy.sh --name "شركة النخبة للتوزيع" --package commercial_trading --preset general_wholesale --admin-username admin
# ==============================================================================
set -euo pipefail

if [ ! -f ".env" ]; then
    echo "ERROR: .env file not found. Copy .env.example to .env and configure it first." >&2
    exit 1
fi

echo "[1/6] Building and starting database + application containers..."
docker compose up -d --build db app

echo "[2/6] Applying Django migrations..."
docker compose exec -T app python manage.py migrate --noinput

echo "[3/6] Collecting static assets..."
docker compose exec -T app python manage.py collectstatic --noinput

echo "[4/6] Running bootstrap_company..."
docker compose exec -T app python manage.py bootstrap_company --non-interactive "$@"

echo "[5/6] Running production deployment readiness checks..."
docker compose exec -T app python manage.py db_deploy_check

echo "[6/6] Starting Nginx and background maintenance worker..."
docker compose up -d nginx cron

echo "Deployment complete. Verify health: curl -fsS http://127.0.0.1/healthz/"

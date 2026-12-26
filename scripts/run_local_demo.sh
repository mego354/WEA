#!/usr/bin/env bash
# ==============================================================================
# Isolated Local Demo Launcher (Bash) — Phase 3
# Creates a 100% isolated SQLite database + media folder under demo_workspace/
# ==============================================================================
set -euo pipefail

MODE="${1:-general}"
DEMO_PASSWORD="${DEMO_PASSWORD:-Demo@2026!}"
PORT="${PORT:-8010}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEMO_DIR="${REPO_ROOT}/demo_workspace"
DEMO_DB="${DEMO_DIR}/demo.sqlite3"
DEMO_MEDIA="${DEMO_DIR}/media"

mkdir -p "${DEMO_MEDIA}/protected"

export DJANGO_ENV=local
export DEBUG=True
export DB_ENGINE=sqlite
export SQLITE_DB_PATH="${DEMO_DB}"
export ALLOW_LOCAL_MEDIA_DEV=1
export STORAGE_BACKEND=local_protected
export MEDIA_ROOT="${DEMO_MEDIA}"
export PROTECTED_MEDIA_ROOT="${DEMO_MEDIA}/protected"
export FIREBASE_SERVICE_ACCOUNT_PATH=""
export FIREBASE_SERVICE_ACCOUNT_JSON=""
export ENABLE_PUSH_NOTIFICATIONS=0

cd "${REPO_ROOT}"
python manage.py migrate --noinput
python manage.py seed_demo_company --mode "${MODE}" --demo-password "${DEMO_PASSWORD}"
python manage.py seed_demo_company --verify-only

echo "=================================================================="
echo " ISOLATED DEMO READY: http://127.0.0.1:${PORT}/"
echo " SuperAdmin: admin@demo.local | Password: ${DEMO_PASSWORD}"
echo " Manager:    manager@demo.local | Accountant: accountant@demo.local"
echo " Field Rep:  rep1@demo.local .. rep5@demo.local | HR: hr@demo.local"
echo "=================================================================="

exec python manage.py runserver "127.0.0.1:${PORT}"

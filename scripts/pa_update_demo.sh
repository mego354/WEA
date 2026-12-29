#!/usr/bin/env bash
# ==============================================================================
# PythonAnywhere Free Tier — One-Command Live Demo Updater
#
# Pulls the latest `demo/pythonanywhere-live-demo` updates in seconds while
# keeping `.env`, `demo_data/`, and disk usage tiny (<140 MB / 512 MB).
#
# Usage:
#   ~/erp-demo/scripts/pa_update_demo.sh                # Pull code + static + migrate + reload
#   ~/erp-demo/scripts/pa_update_demo.sh --reset-data   # Also rebuild demo SQLite DB & demo logo
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
VENV_DIR="${VENV_DIR:-${HOME}/venv}"
REPO_URL="${REPO_URL:-https://github.com/mego354/WEA.git}"
BRANCH="${BRANCH:-demo/pythonanywhere-live-demo}"
RESET_DATA=0

for arg in "$@"; do
    case "$arg" in
        --reset-data) RESET_DATA=1 ;;
        *)
            echo "Unknown option: $arg"
            echo "Usage: $0 [--reset-data]"
            exit 1
            ;;
    esac
done

# Auto-detect PythonAnywhere WSGI file if not explicitly provided
if [ -z "${PA_WSGI_FILE:-}" ]; then
    PA_WSGI_FILE="$(ls /var/www/*_pythonanywhere_com_wsgi.py 2>/dev/null | head -n 1 || true)"
fi

cd "${APP_DIR}"

echo "[1/5] Pulling latest updates from ${BRANCH} ..."
if [ ! -d ".git" ]; then
    echo "      (.git missing — restoring lightweight shallow git tracking in-place)"
    git init -q
    git remote add origin "${REPO_URL}" 2>/dev/null || git remote set-url origin "${REPO_URL}"
fi
git fetch --depth 1 origin "${BRANCH}"
git checkout -B "${BRANCH}" "origin/${BRANCH}"
git reset --hard "origin/${BRANCH}"
# Keep .git compact so free-tier 512 MB disk quota never fills up
git gc --prune=now -q 2>/dev/null || true

source "${VENV_DIR}/bin/activate"
export DJANGO_ENV=demo
export DEMO_MODE=1
export DB_ENGINE=sqlite
export MEDIA_STORAGE_MODE=local_protected
export ENABLE_PUSH_NOTIFICATIONS=False

echo "[2/5] Checking Python dependencies (requirements-pa-free.txt) ..."
mkdir -p "${APP_DIR}/demo_data"
REQ_HASH_FILE="${APP_DIR}/demo_data/.req_pa_free.sha256"
NEW_HASH="$(sha256sum "${APP_DIR}/requirements-pa-free.txt" | awk '{print $1}')"
OLD_HASH="$(cat "${REQ_HASH_FILE}" 2>/dev/null || true)"
if [ "${NEW_HASH}" != "${OLD_HASH}" ]; then
    echo "      Requirements changed — installing updates with --no-cache-dir ..."
    pip install --no-cache-dir -r "${APP_DIR}/requirements-pa-free.txt"
    rm -rf "${HOME}/.cache/pip"
    echo "${NEW_HASH}" > "${REQ_HASH_FILE}"
else
    echo "      Dependencies unchanged (skipped pip install)."
fi

echo "[3/5] Collecting static files (ERP + Landing Page) ..."
python manage.py collectstatic --clear --noinput --verbosity=0

if [ "${RESET_DATA}" -eq 1 ] || [ ! -f "${APP_DIR}/demo_data/demo.sqlite3" ]; then
    echo "[4/5] Rebuilding fresh SQLite demo DB & synthetic logo ..."
    python manage.py reset_live_demo --mode "${DEMO_MODE_PERSONA:-general}" --clean-caches
else
    echo "[4/5] Applying any new Django migrations (keeping current demo data) ..."
    python manage.py migrate --noinput --verbosity=0
fi

echo "[5/5] Reloading PythonAnywhere web app ..."
if [ -n "${PA_WSGI_FILE}" ] && [ -f "${PA_WSGI_FILE}" ]; then
    touch "${PA_WSGI_FILE}"
    echo "      Reloaded via WSGI: ${PA_WSGI_FILE}"
else
    echo "      (No PA WSGI file found locally — click Reload in the Web tab if needed.)"
fi

echo "Done! Current commit: $(git rev-parse --short HEAD)"
du -sh "${APP_DIR}" "${VENV_DIR}" "${HOME}" 2>/dev/null || true


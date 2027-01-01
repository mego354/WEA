#!/usr/bin/env bash
# ==============================================================================
# PythonAnywhere Free Tier — One-Command / Scheduled Daily Demo Data Reset
#
# Paste this script path directly into PythonAnywhere's "Tasks" tab (Daily):
#   /home/<username>/erp-demo/scripts/pa_reset_demo.sh
#
# Or run manually anytime in a PythonAnywhere Bash console!
# Rebuilds SQLite atomically with zero downtime and touches WSGI to reload cleanly.
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
VENV_DIR="${VENV_DIR:-${HOME}/venv}"
DEMO_MODE_PERSONA="${DEMO_MODE_PERSONA:-general}"

# Auto-detect PythonAnywhere WSGI file if not explicitly provided
if [ -z "${PA_WSGI_FILE:-}" ]; then
    PA_WSGI_FILE="$(ls /var/www/*_pythonanywhere_com_wsgi.py 2>/dev/null | head -n 1 || true)"
fi

cd "${APP_DIR}"
source "${VENV_DIR}/bin/activate"

export DJANGO_ENV=demo
export DEMO_MODE=1
export DB_ENGINE=sqlite
export MEDIA_STORAGE_MODE=local_protected
export ENABLE_PUSH_NOTIFICATIONS=False

# DEMO_PASSWORD is resolved safely inside `reset_live_demo` with strict priority:
# 1) Explicitly exported DEMO_PASSWORD env var
# 2) DEMO_PASSWORD configured in `${APP_DIR}/.env` (parsed safely without shell execution)
# 3) Clear fail-closed error if missing (never falls back to any published default)
python manage.py reset_live_demo \
    --mode "${DEMO_MODE_PERSONA}" \
    --wsgi-file "${PA_WSGI_FILE}" \
    --clean-caches

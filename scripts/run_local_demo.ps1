# ==============================================================================
# Isolated Local Demo Launcher (PowerShell) — Phase 3
# Creates a 100% isolated SQLite database + media folder under demo_workspace/
# NEVER touches production, wea_local, or media/.
# ==============================================================================
param(
    [ValidateSet("general", "pharma")]
    [string]$Mode = "general",
    [string]$DemoPassword = "Demo@2026!",
    [int]$Port = 8010,
    [switch]$Reset,
    [switch]$NoRunServer
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$DemoDir = Join-Path $RepoRoot "demo_workspace"
$DemoDb = Join-Path $DemoDir "demo.sqlite3"
$DemoMedia = Join-Path $DemoDir "media"

if ($Reset -and (Test-Path $DemoDir)) {
    Write-Host "Resetting isolated demo_workspace/ ..." -ForegroundColor Yellow
    Remove-Item -Recurse -Force $DemoDir
}

New-Item -ItemType Directory -Force -Path $DemoMedia | Out-Null

$env:DJANGO_ENV = "local"
$env:DEBUG = "True"
$env:DB_ENGINE = "sqlite"
$env:SQLITE_DB_PATH = $DemoDb
$env:ALLOW_LOCAL_MEDIA_DEV = "1"
$env:STORAGE_BACKEND = "local_protected"
$env:MEDIA_ROOT = $DemoMedia
$env:PROTECTED_MEDIA_ROOT = (Join-Path $DemoMedia "protected")
$env:FIREBASE_SERVICE_ACCOUNT_PATH = ""
$env:FIREBASE_SERVICE_ACCOUNT_JSON = ""
$env:ENABLE_PUSH_NOTIFICATIONS = "0"

Push-Location $RepoRoot
try {
    Write-Host "1/3 Running migrations on isolated demo DB ($DemoDb)..." -ForegroundColor Cyan
    python manage.py migrate --noinput
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "2/3 Seeding synthetic fictional demo company (mode=$Mode)..." -ForegroundColor Cyan
    python manage.py seed_demo_company --mode $Mode --demo-password $DemoPassword
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host "3/3 Verifying 100% demo privacy sign-off..." -ForegroundColor Cyan
    python manage.py seed_demo_company --verify-only
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

    Write-Host ""
    Write-Host "==================================================================" -ForegroundColor Green
    Write-Host " ISOLATED DEMO READY (http://127.0.0.1:$Port/)" -ForegroundColor Green
    Write-Host "==================================================================" -ForegroundColor Green
    Write-Host " Demo Accounts (Password: $DemoPassword):"
    Write-Host "   - SuperAdmin : admin@demo.local"
    Write-Host "   - Manager    : manager@demo.local / manager2@demo.local"
    Write-Host "   - Accountant : accountant@demo.local / accountant2@demo.local"
    Write-Host "   - Field Reps : rep1@demo.local .. rep5@demo.local"
    Write-Host "   - Warehouse  : warehouse@demo.local"
    Write-Host "   - HR         : hr@demo.local"
    Write-Host ""
    Write-Host " 12-Screen Shot List: /home/, /contacts/, /sales/, /sales/customers/accounts/,"
    Write-Host "   /inventory/stock/?tab=lots, /treasury/vaults/, /finance/dashboard/,"
    Write-Host "   /finance/statements/, /agenda/, /planned-visits/, /hr/attendance/, /hr/payroll/"
    Write-Host "==================================================================" -ForegroundColor Green

    if (-not $NoRunServer) {
        python manage.py runserver "127.0.0.1:$Port"
    }
} finally {
    Pop-Location
}

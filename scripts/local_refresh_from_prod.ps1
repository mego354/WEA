<#
.SYNOPSIS
  Safely refresh local Windows MySQL (wea_local) from a verified PythonAnywhere production backup.
  NEVER connects local Django to production; ALWAYS backs up local DB first and requires confirmation.
.EXAMPLE
  # Restore from a backup file already downloaded locally:
  .\scripts\local_refresh_from_prod.ps1 -BackupFile "backups\db\mysql_daily_20261204_030000.sql.gz"

  # Download latest backup from PythonAnywhere via SCP (requires SSH on paid PA account) and restore:
  .\scripts\local_refresh_from_prod.ps1 -DownloadFromPA -PAUser "Projecting" -PAHost "ssh.pythonanywhere.com"
#>
param(
    [string]$BackupFile = "",
    [switch]$DownloadFromPA,
    [string]$PAUser = "Projecting",
    [string]$PAHost = "ssh.pythonanywhere.com",
    [string]$PARemoteBackupDir = "/home/Projecting/backups/db",
    [switch]$SanitizePushTokens
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

Write-Host "=== 1. Checking local MySQL Windows Service ===" -ForegroundColor Cyan
$mysqlSvc = Get-Service -Name "MySQL*" -ErrorAction SilentlyContinue | Where-Object { $_.Status -eq "Running" } | Select-Object -First 1
if (-not $mysqlSvc) {
    throw "No running local MySQL Windows service found. Start MySQL80 or MySQL90 in Services first."
}
Write-Host "Running service: $($mysqlSvc.Name) ($($mysqlSvc.Status))" -ForegroundColor Green

Write-Host "`n=== 2. Checking local Django database status ===" -ForegroundColor Cyan
$statusJson = python manage.py db_status --json
if ($LASTEXITCODE -ne 0) { throw "Failed to query db_status." }
$status = $statusJson | ConvertFrom-Json
if ($status.django_env -ne "local") {
    throw "SAFETY BLOCK: DJANGO_ENV is '$($status.django_env)'. This script only runs when DJANGO_ENV=local."
}
if ($status.host -like "*pythonanywhere-services.com*") {
    throw "SAFETY BLOCK: Local DB host points to PythonAnywhere ($($status.host)). Aborting."
}
Write-Host "Active local target: $($status.vendor) -> $($status.host):$($status.port)/$($status.database)" -ForegroundColor Green

if ($DownloadFromPA) {
    Write-Host "`n=== 3. Downloading latest verified backup from PythonAnywhere ===" -ForegroundColor Cyan
    $localDir = Join-Path $RepoRoot "backups\db"
    New-Item -ItemType Directory -Force -Path $localDir | Out-Null
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $latestRemote = ssh "$PAUser@$PAHost" "ls -1t $PARemoteBackupDir/mysql_*.sql.gz 2>/dev/null | head -n 1"
        if ($LASTEXITCODE -ne 0 -or -not $latestRemote) {
            throw "No MySQL backup (.sql.gz) found in $PARemoteBackupDir on $PAHost."
        }
        $latestRemote = ($latestRemote | Select-Object -Last 1).Trim()
        $fileName = Split-Path -Leaf $latestRemote
        $BackupFile = Join-Path $localDir $fileName
        Write-Host "Downloading $latestRemote -> $BackupFile ..."
        scp "$PAUser@$PAHost`:$latestRemote" "$BackupFile"
        if ($LASTEXITCODE -ne 0) {
            throw "Failed to download $latestRemote via scp."
        }
        scp "$PAUser@$PAHost`:$latestRemote.sha256" "$BackupFile.sha256"
    } finally {
        $ErrorActionPreference = $prevEap
    }
}

if (-not $BackupFile -or -not (Test-Path $BackupFile)) {
    throw "Backup file not specified or not found. Pass -BackupFile <path> or -DownloadFromPA."
}

Write-Host "`n=== 4. Verifying backup integrity ===" -ForegroundColor Cyan
python manage.py db_verify_backup "$BackupFile"
if ($LASTEXITCODE -ne 0) { throw "Backup verification FAILED. Aborting restore." }

$targetDb = $status.database
Write-Host "`nWARNING: This will replace LOCAL database '$targetDb' with '$BackupFile'." -ForegroundColor Yellow
Write-Host "A pre-restore safety backup of '$targetDb' will be created automatically first." -ForegroundColor Yellow
$confirm = Read-Host "Type '$targetDb' to confirm local restore"
if ($confirm -ne $targetDb) {
    Write-Host "Restore cancelled." -ForegroundColor Red
    exit 1
}

Write-Host "`n=== 5. Restoring into local database '$targetDb' ===" -ForegroundColor Cyan
python manage.py db_restore "$BackupFile" --confirm "$targetDb"
if ($LASTEXITCODE -ne 0) { throw "Restore failed." }

if ($SanitizePushTokens) {
    Write-Host "`n=== 6. Sanitizing FCM push device tokens locally ===" -ForegroundColor Cyan
    python -c "import os, django; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings'); django.setup(); from notifications.models import NotificationDevice; n = NotificationDevice.objects.update(is_active=False); print(f'Deactivated {n} NotificationDevice rows locally.')"
}

Write-Host "`n=== 7. Running post-restore db_check ===" -ForegroundColor Cyan
python manage.py db_check
exit $LASTEXITCODE

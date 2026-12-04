<#
.SYNOPSIS
  Create a consistent, verified backup of the currently configured local database (MySQL or SQLite).
.EXAMPLE
  .\scripts\local_backup.ps1
  .\scripts\local_backup.ps1 -Label before-feature-x
#>
param(
    [string]$Label = "manual"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

Write-Host "=== Checking active database environment ===" -ForegroundColor Cyan
python manage.py db_status
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "`n=== Creating verified backup (label=$Label) ===" -ForegroundColor Cyan
python manage.py db_backup --label $Label
exit $LASTEXITCODE

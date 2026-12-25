<#
.SYNOPSIS
  JOBHUNTER AI — Verified Local Backup (SQLite + Tracker + Tailored Resumes + Cover Letters + Non-Secret Config).
.DESCRIPTION
  Strictly excludes .env, secrets/, database/vault/, and browser_data/.
  Optionally pass -Prune -KeepDays 30 to clean up older backup files.
#>
param(
    [switch]$Prune,
    [int]$KeepDays = 30
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

Write-Host "Running JOBHUNTER AI local backup (secrets excluded)..." -ForegroundColor Cyan
py -3.13 main.py backup-all

if ($Prune) {
    $Cutoff = (Get-Date).AddDays(-[Math]::Abs($KeepDays))
    $BackupDir = Join-Path $ProjectRoot "database\backups"
    $OldFiles = Get-ChildItem -Path $BackupDir -File | Where-Object { $_.LastWriteTime -lt $Cutoff }
    Write-Host "Pruning $($OldFiles.Count) backup file(s) older than $KeepDays days..." -ForegroundColor Yellow
    $OldFiles | Remove-Item -Force
}

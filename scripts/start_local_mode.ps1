<#
.SYNOPSIS
  JOBHUNTER AI — Local-First Startup & Missed-Window Recovery Helper (Zero-Cost Windows Host).
.DESCRIPTION
  Checks local health, recovers ONLY overdue safe windows (discovery/monitoring/current 6h Excel report)
  under PID locks and DB leases (zero duplicate submissions or reports), and optionally starts the
  local FastAPI dashboard (not required for scheduled background tasks).
#>
param(
    [switch]$DryRun,
    [switch]$StartDashboard
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

Write-Host "=== JOBHUNTER AI Local-First Mode Startup ===" -ForegroundColor Cyan
py -3.13 main.py health

if ($DryRun) {
    Write-Host ""
    Write-Host "Checking missed execution windows (dry-run)..." -ForegroundColor Yellow
    py -3.13 main.py recover-missed --dry-run
} else {
    Write-Host ""
    Write-Host "Recovering overdue safe windows (if any)..." -ForegroundColor Yellow
    py -3.13 main.py recover-missed
}

if ($StartDashboard) {
    Write-Host ""
    Write-Host "Starting local FastAPI dashboard on http://127.0.0.1:8787 ..." -ForegroundColor Green
    py -3.13 dashboard/local_server.py
} else {
    Write-Host ""
    Write-Host "Note: Dashboard does NOT need to remain open for Windows Task Scheduler runs." -ForegroundColor Gray
}

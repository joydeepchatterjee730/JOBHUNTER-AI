<#
.SYNOPSIS
  JOBHUNTER AI - Reproducible Windows 11 Setup Script (Zero-Cost Local-First).
.DESCRIPTION
  Creates a local Python virtual environment (.venv), installs requirements.txt,
  installs Playwright Chromium, initializes a fresh SQLite database from migrations
  (in safe MODE_1_PREPARE_ONLY), and runs a health check. Contains zero personal data.
#>
param(
    [switch]$SkipPlaywright
)

$ErrorActionPreference = "Continue"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

Write-Host "=== JOBHUNTER AI Fresh Windows Setup ===" -ForegroundColor Cyan

if (-not (Test-Path ".venv")) {
    Write-Host "[1/5] Creating Python virtual environment (.venv)..." -ForegroundColor Yellow
    py -3.13 -m venv .venv
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Python 3.13 not found via 'py -3.13'; trying 'python -m venv .venv'..." -ForegroundColor Yellow
        python -m venv .venv
    }
}

$VenvPy = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
    Write-Error "Virtual environment Python not found at $VenvPy"
    exit 1
}

Write-Host "[2/5] Installing Python dependencies..." -ForegroundColor Yellow
& $VenvPy -m pip install --upgrade pip
& $VenvPy -m pip install -r requirements.txt

if (-not $SkipPlaywright) {
    Write-Host "[3/5] Installing Playwright Chromium browser..." -ForegroundColor Yellow
    & $VenvPy -m playwright install chromium
} else {
    Write-Host "[3/5] Skipping Playwright browser install (-SkipPlaywright)." -ForegroundColor Gray
}

Write-Host "[4/5] Copying example templates if missing..." -ForegroundColor Yellow
if (-not (Test-Path ".env") -and (Test-Path ".env.example")) {
    Copy-Item ".env.example" ".env"
}
if (-not (Test-Path "profile\master_profile.json") -and (Test-Path "profile\master_profile.example.json")) {
    Copy-Item "profile\master_profile.example.json" "profile\master_profile.json"
}

Write-Host "[5/5] Initializing fresh SQLite database, Excel tracker, and health check..." -ForegroundColor Yellow
& $VenvPy main.py setup
& $VenvPy main.py health

Write-Host ""
Write-Host "Setup complete! Mode defaults safely to MODE_1_PREPARE_ONLY (zero auto-submissions)." -ForegroundColor Green
Write-Host "Next steps: edit .env and profile\master_profile.json, then follow docs\GMAIL_SETUP.md."

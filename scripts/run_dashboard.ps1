<#
.SYNOPSIS
  JOBHUNTER AI - Single-instance localhost dashboard launcher (Zero-Cost Local-First).
.DESCRIPTION
  Checks whether port 8787 already has an active listener before starting uvicorn/FastAPI.
  Binds strictly to 127.0.0.1:8787 and writes operational logs under logs/.
  Uses Start-Process so Windows PowerShell 5.1 does not treat uvicorn stderr INFO lines as fatal errors.
#>
$ErrorActionPreference = "Continue"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$LogDir = Join-Path $ProjectRoot "logs"
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir | Out-Null }
$OutLog = Join-Path $LogDir "dashboard.log"
$ErrLog = Join-Path $LogDir "dashboard_err.log"

$Existing = Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue
if ($Existing) {
    $GuardLog = Join-Path $LogDir "dashboard_guard.log"
    $ts = (Get-Date).ToUniversalTime().ToString("o")
    Add-Content -Path $GuardLog -Value "[$ts] Dashboard already listening on port 8787 (PID $($Existing[0].OwningProcess)); exiting without starting duplicate." -ErrorAction SilentlyContinue
    exit 0
}

$env:DASHBOARD_HOST = "127.0.0.1"
$env:DASHBOARD_PORT = "8787"
$PythonExe = "C:\Program Files\Python313\python.exe"
$ScriptPath = Join-Path $ProjectRoot "dashboard\local_server.py"
$ts = (Get-Date).ToUniversalTime().ToString("o")
Add-Content -Path $OutLog -Value "[$ts] Starting JOBHUNTER AI dashboard on http://127.0.0.1:8787 ..."

$proc = Start-Process -FilePath $PythonExe -ArgumentList "`"$ScriptPath`"" -WorkingDirectory $ProjectRoot -NoNewWindow -PassThru -Wait -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog
exit $proc.ExitCode

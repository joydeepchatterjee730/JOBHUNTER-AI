# Troubleshooting Guide

| Symptom | Cause | Fix |
|---|---|---|
| PowerShell 5.1 parser errors (`Unexpected token ')'`, garbled `â€”`) | UTF-8 without BOM containing Unicode em-dashes decoded as Windows-1252 | Keep `.ps1` scripts ASCII-only (or UTF-8 with BOM) and validate with `[System.Management.Automation.Language.Parser]::ParseFile` |
| `run_dashboard.ps1` exits immediately with `NativeCommandError` | PowerShell 5.1 wraps uvicorn stderr `INFO` lines as fatal errors under `$ErrorActionPreference="Stop"` | Use `Start-Process -RedirectStandardOutput -RedirectStandardError -Wait` (already fixed in `scripts/run_dashboard.ps1`) |
| `PermissionError: [WinError 5]` on `Job_Application_Tracker.xlsx` | Excel or a concurrent scheduled run has the workbook locked | Close Excel or wait for the scheduled task to finish, then re-run `py -3.13 main.py tracker` |
| `schtasks /Create` returns `ERROR: Access is denied` | Task was registered elevated or contains `LogonTrigger` requiring admin | Run the `schtasks /Create` command from **Administrator PowerShell** (or use the Windows Startup folder shortcut for the dashboard) |
| Gmail returns `invalid_choice` or `TOKEN_EXPIRED_REFRESH_AVAILABLE` | Missing readonly scope or expired access token | `build_service()` auto-refreshes; if revoked, re-run `py -3.13 main.py auth gmail --include-readonly` |
| Action link returns `HTTP 400 TOKEN_ALREADY_USED` / `TOKEN_EXPIRED` | Single-use 72h token was already consumed or expired | Run `py -3.13 main.py notify-checkpoints` for a fresh action link (only if still blocked) |
| `database/jobs.db` vs accidental `jobhunter.db` | Legacy typo path | `core/config.py` always targets `database/jobs.db`; delete unused 0-byte `jobhunter.db` if encountered |
| Port `8787` already in use | Previous dashboard still running | `scripts/run_dashboard.ps1` skips starting a duplicate; find existing PID via `Get-NetTCPConnection -LocalPort 8787 -State Listen` |
| Clever AI Google login says browser may not be secure | Bundled Playwright Chromium blocked by Google | Use installed Google Chrome via `py -3.13 main.py clever-login` (`channel="chrome"`, dedicated `browser_data/clever_chrome_profile`) |
| `ServerNotFoundError: gmail.googleapis.com` | Offline / firewall / sandboxed shell | Restore internet access or run outside restricted network sandbox |

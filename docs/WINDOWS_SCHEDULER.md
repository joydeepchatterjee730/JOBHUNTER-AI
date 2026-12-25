# Windows Task Scheduler & Local Operations

## Recommended Schedules (Zero-Cost Local-First)
Generate XMLs with:
```powershell
py -3.13 main.py schedule-all
```

| Task Name | Interval | Command | Behavior |
|---|---|---|---|
| `\JOBHUNTER_AI` | `PT2H` | `main.py run-scheduled` | Discovery, eval, prep (+ auto-submit when `AUTO_SUBMIT_WITH_HUMAN_VERIFICATION` is enabled; pass `--safe-only` for zero submissions) |
| `\JOBHUNTER_AI_MONITOR` | `PT2H` | `main.py monitor-applications` | Gmail inbox + explicit 8-state portal monitor + retry queue |
| `\JOBHUNTER_AI_REPORT` | `PT6H` | `main.py send-report` | Atomic 8-sheet Excel sync + consolidated report email |

All generated XMLs set `StartWhenAvailable=true` (missed-run recovery on wake), `MultipleInstancesPolicy=IgnoreNew`, `DisallowStartIfOnBatteries=false`, `StopIfGoingOnBatteries=false`, `WakeToRun=false`, and `RestartOnFailure` (`PT10M`, count `3`).

## Register, Inspect & Disable
```powershell
# Register (run in Administrator PowerShell if prompted for elevation):
schtasks /Create /TN "JOBHUNTER_AI" /XML "output\reports\JOBHUNTER_AI_task.xml" /F
schtasks /Create /TN "JOBHUNTER_AI_MONITOR" /XML "output\reports\JOBHUNTER_AI_MONITOR_task.xml" /F
schtasks /Create /TN "JOBHUNTER_AI_REPORT" /XML "output\reports\JOBHUNTER_AI_REPORT_task.xml" /F

# Inspect:
schtasks /Query /TN "JOBHUNTER_AI" /FO LIST /V

# Disable:
schtasks /Change /TN "JOBHUNTER_AI" /DISABLE
```

## Power Management & Dashboard Auto-Start
- `scripts/configure_windows_power.ps1`: Read-only by default (pass `-Apply` to prevent AC sleep while turning display off after 10 min; leaves lid-close & Windows security untouched).
- `scripts/run_dashboard.ps1`: Single-instance localhost launcher (`127.0.0.1:8787`, logs to `logs/dashboard.log`, guard log to `logs/dashboard_guard.log`).

## PC-Off Limitation
When Windows is powered off or sleeping, **all background automation pauses (`OFFLINE_PAUSED`)**. On wake/logon, overdue safe windows recover via `StartWhenAvailable` or `scripts/start_local_mode.ps1` without replaying duplicate submissions, notifications, or reports.

<#
.SYNOPSIS
  JOBHUNTER AI - Safe Windows Power Management Inspector & Optional Configurator (Zero-Cost Local-First).
.DESCRIPTION
  By default (without -Apply), reads current AC/DC sleep, display timeout, hibernate, and scheduled-task power settings
  WITHOUT changing anything. Pass -Apply ONLY when you want to prevent sleep on AC power while allowing the
  display to turn off independently. Never disables Windows Defender, Firewall, or lock-screen security.
#>
param(
    [switch]$Apply,
    [int]$DisplayTimeoutMinutesAC = 10
)

$ErrorActionPreference = "Continue"

Write-Host "=== JOBHUNTER AI Windows Power Management Status ===" -ForegroundColor Cyan
Write-Host ""
Write-Host "[1] Active Power Scheme:" -ForegroundColor Yellow
powercfg /getactivescheme

Write-Host ""
Write-Host "[2] Current Sleep / Standby / Display Timeouts (SUB_SLEEP & SUB_VIDEO):" -ForegroundColor Yellow
powercfg /query SCHEME_CURRENT SUB_SLEEP STANDBYIDLE
powercfg /query SCHEME_CURRENT SUB_VIDEO VIDEOIDLE

Write-Host ""
Write-Host "[3] Current Lid-Close Action (Laptops - SUB_BUTTONS LIDACTION):" -ForegroundColor Yellow
powercfg /query SCHEME_CURRENT SUB_BUTTONS LIDACTION

Write-Host ""
Write-Host "[4] Scheduled Tasks Power Settings:" -ForegroundColor Yellow
Get-ScheduledTask -TaskName "JOBHUNTER_AI","JOBHUNTER_AI_MONITOR","JOBHUNTER_AI_REPORT" -ErrorAction SilentlyContinue |
    ForEach-Object {
        $s = $_.Settings
        [PSCustomObject]@{
            TaskName                 = $_.TaskName
            State                    = $_.State
            StartWhenAvailable       = $s.StartWhenAvailable
            DisallowStartOnBatteries = $s.DisallowStartOnBatteries
            StopIfGoingOnBatteries   = $s.StopIfGoingOnBatteries
            WakeToRun                = $s.WakeToRun
            MultipleInstances        = $s.MultipleInstances
        }
    } | Format-Table -AutoSize

if (-not $Apply) {
    Write-Host ""
    Write-Host "=== DRY RUN / READ-ONLY MODE (No settings changed) ===" -ForegroundColor Green
    Write-Host "To prevent sleep on AC power while letting display turn off after $DisplayTimeoutMinutesAC min:"
    Write-Host "  powershell -ExecutionPolicy Bypass -File scripts\configure_windows_power.ps1 -Apply"
    Write-Host ""
    Write-Host "Laptop lid-close note (NOT changed automatically for thermal/battery safety):"
    Write-Host "  If keeping a laptop plugged in with lid closed on a flat well-ventilated desk,"
    Write-Host "  you can manually set 'When I close the lid' -> 'Do nothing' (Plugged in only) in:"
    Write-Host "  Control Panel -> Power Options -> Choose what closing the lid does."
    Write-Host "  Do NOT leave a laptop inside a bag while lid-close sleep is disabled."
    exit 0
}

Write-Host ""
Write-Host "=== APPLYING SAFE AC POWER SETTINGS (Windows security & lock-screen untouched) ===" -ForegroundColor Cyan
# Disable sleep on AC power (0 = never)
powercfg /change standby-timeout-ac 0
# Disable hibernate on AC power (0 = never)
powercfg /change hibernate-timeout-ac 0
# Turn display off independently on AC power to save energy & screen wear
powercfg /change monitor-timeout-ac $DisplayTimeoutMinutesAC

Write-Host "Applied: standby-timeout-ac=0, hibernate-timeout-ac=0, monitor-timeout-ac=$DisplayTimeoutMinutesAC min." -ForegroundColor Green
Write-Host "Battery timeouts, lock screen, Defender, Firewall, and lid-close action were NOT changed."
Write-Host "Run with no flags to verify updated values anytime."

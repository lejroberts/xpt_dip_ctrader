<#
  install_tasks.ps1 — register the recorder and the bot as Windows Scheduled
  Tasks that start at logon and restart if they die.

  Run from an ELEVATED PowerShell:
      Set-ExecutionPolicy -Scope Process Bypass
      .\deploy\install_tasks.ps1

  This installs the bot in DRY-RUN. Going live is a separate, deliberate command
  (see the bottom of this file), taken only after GATE 3.

  Why Task Scheduler and not a service: the MetaTrader 5 terminal is a desktop
  application. The Python API attaches to a running terminal in the user's
  session. A session-0 Windows service cannot see it. This is also why the LXC
  container cannot run this bot at all — see docs/WINDOWS_SETUP.md.
#>

param(
    [string]$Python = "python",
    [switch]$Live,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$Root   = Split-Path -Parent $PSScriptRoot
$User   = "$env:USERDOMAIN\$env:USERNAME"

$Tasks = @(
    @{ Name = "XPTDIP-Recorder"; Script = "src\recorder.py";    Args = "--backfill" },
    @{ Name = "XPTDIP-Bot";      Script = "src\xpt_dip_bot.py"; Args = "" }
)

if ($Uninstall) {
    foreach ($t in $Tasks) {
        if (Get-ScheduledTask -TaskName $t.Name -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $t.Name -Confirm:$false
            Write-Host "removed $($t.Name)"
        }
    }
    exit 0
}

if (-not (Test-Path (Join-Path $Root "config.env"))) {
    throw "config.env not found in $Root. Copy config.env.template and fill it in first."
}

Write-Host "preflight..." -ForegroundColor Cyan
Push-Location $Root
& $Python "src\preflight.py"
$pre = $LASTEXITCODE
Pop-Location
if ($pre -ne 0) { throw "preflight failed. Fix the FAIL lines before installing tasks." }

foreach ($t in $Tasks) {
    $args = $t.Args
    if ($Live -and $t.Name -eq "XPTDIP-Bot") {
        Write-Host ""
        Write-Host "  You are installing the BOT IN LIVE MODE (demo account)." -ForegroundColor Yellow
        Write-Host "  It will send real orders to the demo broker." -ForegroundColor Yellow
        $answer = Read-Host "  Type LIVE to confirm"
        if ($answer -cne "LIVE") { throw "not confirmed — nothing installed" }
        $args = "--live"
    }

    $action = New-ScheduledTaskAction -Execute $Python `
        -Argument "$($t.Script) $args".Trim() -WorkingDirectory $Root
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $User
    $settings = New-ScheduledTaskSettingsSet `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
        -ExecutionTimeLimit (New-TimeSpan -Days 0) `
        -MultipleInstances IgnoreNew -StartWhenAvailable

    if (Get-ScheduledTask -TaskName $t.Name -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $t.Name -Confirm:$false
    }
    Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger $trigger `
        -Settings $settings -RunLevel Limited -User $User | Out-Null
    Write-Host "installed $($t.Name)  ->  $Python $($t.Script) $args" -ForegroundColor Green
}

Write-Host ""
Write-Host "Both tasks start at logon and restart within a minute if they exit."
Write-Host "Start them now with:   Start-ScheduledTask XPTDIP-Recorder ; Start-ScheduledTask XPTDIP-Bot"
Write-Host "Stop everything with:  New-Item journal\STOP -ItemType File"
Write-Host ""
Write-Host "The bot is installed in DRY-RUN unless you passed -Live."
Write-Host "After GATE 3 and Leon's approval, re-run:  .\deploy\install_tasks.ps1 -Live"

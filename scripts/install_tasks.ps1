# FR-SCH-4: register the reels-bot scheduled tasks in Windows Task Scheduler.
#
# Run from an elevated PowerShell in the repo folder:
#     powershell -ExecutionPolicy Bypass -File scripts\install_tasks.ps1
#
# Every task is set to "run whether user is logged on or not" (which is why
# Windows asks for your account password once) and "wake the computer to run".
# Re-running the script replaces the tasks. Remove them with -Uninstall.

[CmdletBinding()]
param(
    [string]$ProduceTime = "01:00",
    [string]$StatsTime = "03:00",
    [string]$CleanupTime = "04:00",
    [int]$PublishEveryMinutes = 30,
    [string]$LogPath = "",
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
if ($LogPath) {
    # The dashboard starts this script elevated and shows this log afterwards.
    New-Item -ItemType Directory -Force (Split-Path $LogPath) | Out-Null
    Start-Transcript -Path $LogPath -Force | Out-Null
}
trap {
    Write-Host "FAILED: $_" -ForegroundColor Red
    if ($LogPath) {
        Stop-Transcript | Out-Null
        Read-Host "Press Enter to close"
    }
    exit 1
}
$TaskFolder = "\ReelsBot\"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$Exe = Join-Path $Root ".venv\Scripts\reels-bot.exe"

function Remove-ReelsTasks {
    Get-ScheduledTask -TaskPath $TaskFolder -ErrorAction SilentlyContinue |
        Unregister-ScheduledTask -Confirm:$false
}

if ($Uninstall) {
    Remove-ReelsTasks
    Write-Host "Removed all tasks under $TaskFolder"
    if ($LogPath) { Stop-Transcript | Out-Null }
    return
}

if (-not (Test-Path $Exe)) {
    throw "Not found: $Exe. Create the venv and run 'pip install -e .[all]' first (see SETUP.md)."
}

$Credential = Get-Credential -UserName "$env:USERDOMAIN\$env:USERNAME" `
    -Message "Your Windows password, so the tasks can run while you are signed out"
$User = $Credential.UserName
$Password = $Credential.GetNetworkCredential().Password

$Settings = New-ScheduledTaskSettingsSet `
    -WakeToRun `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 4)

function New-ReelsAction([string]$Arguments) {
    # cmd /c so stdout/stderr land in data\logs\task-<name>.log as well as the JSON logs.
    $logName = ($Arguments -split " ")[0]
    $log = Join-Path $Root "data\logs\task-$logName.log"
    $cmd = "/c set REELS_BOT_HOME=$Root&& `"$Exe`" $Arguments >> `"$log`" 2>&1"
    New-ScheduledTaskAction -Execute "cmd.exe" -Argument $cmd -WorkingDirectory $Root
}

function Register-ReelsTask([string]$Name, $Trigger, [string]$Arguments, [string]$Description) {
    Register-ScheduledTask -TaskPath $TaskFolder -TaskName $Name `
        -Action (New-ReelsAction $Arguments) -Trigger $Trigger -Settings $Settings `
        -User $User -Password $Password -RunLevel Limited `
        -Description $Description -Force | Out-Null
    Write-Host "Registered $TaskFolder$Name"
}

New-Item -ItemType Directory -Force (Join-Path $Root "data\logs") | Out-Null
Remove-ReelsTasks

# FR-SCH-1: produce once a day (local PC time; default 01:00 Asia/Colombo).
Register-ReelsTask "produce" (New-ScheduledTaskTrigger -Daily -At $ProduceTime) `
    "produce" "Make videos for the next day's slots plus one spare (FR-SCH-1)"

# FR-SCH-2: publish-due every 30 minutes, forever.
$publishTrigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date `
    -RepetitionInterval (New-TimeSpan -Minutes $PublishEveryMinutes)
Register-ReelsTask "publish-due" $publishTrigger `
    "publish-due" "Post queued videos whose slot has passed (FR-SCH-2)"

# FR-STAT-1: stats at 48 h and 7 days, plus token refresh and the weekly report.
Register-ReelsTask "collect-stats" (New-ScheduledTaskTrigger -Daily -At $StatsTime) `
    "collect-stats" "Pull 48-hour and 7-day stats (FR-STAT-1)"

Register-ReelsTask "cleanup" (New-ScheduledTaskTrigger -Daily -At $CleanupTime) `
    "cleanup" "Delete old work folders"

Write-Host ""
Write-Host "Done. Check them in Task Scheduler under 'ReelsBot', or run:"
Write-Host "    Get-ScheduledTask -TaskPath '$TaskFolder' | Get-ScheduledTaskInfo"
Write-Host "Also allow wake timers: Power Options > Change plan settings > Advanced > Sleep > Allow wake timers = Enable."
if ($LogPath) { Stop-Transcript | Out-Null }

param(
    [string]$TaskName = "WeChatStudyReminder",
    [string]$LauncherPath = ""
)

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

if ([string]::IsNullOrWhiteSpace($LauncherPath)) {
    $LauncherPath = Join-Path $scriptDir "start_study_reminder_windows.ps1"
}

if (-not (Test-Path $LauncherPath)) {
    throw "launcher not found: $LauncherPath"
}

$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument ('-NoProfile -ExecutionPolicy Bypass -File "{0}"' -f $LauncherPath)
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -MultipleInstances Ignore `
    -StartWhenAvailable

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Start the WeChat study reminder in WSL tmux on user logon." `
    -Force | Out-Null

Write-Output "scheduled task installed: $TaskName"

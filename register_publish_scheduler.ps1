$ErrorActionPreference = "Stop"

# Daily web publishing of allowlisted scheduler-report artifacts:
# US theme index (07:30) + FRED credit-crunch (08:00) are caught by the
# morning run; the evening run also picks up the 21:00 DRAMeXchange crawl.
# KIS balance/performance messages are excluded by design (see publisher).

$project = "C:\Users\user\PycharmProjects\telegram-reports-web"
$taskName = "TelegramReportsWebPublish"
$bat = Join-Path $project "run_publish.bat"

if (-not (Test-Path -LiteralPath $bat)) {
    throw "Batch file not found: $bat"
}

$action = New-ScheduledTaskAction -Execute $bat -WorkingDirectory $project
$triggers = @(
    (New-ScheduledTaskTrigger -Daily -At "08:35"),
    (New-ScheduledTaskTrigger -Daily -At "21:35")
)
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30)

$task = New-ScheduledTask -Action $action -Trigger $triggers -Settings $settings `
    -Description "Daily 08:35/21:35 KST. Publish US theme/FRED/KOFIA/memory-price artifacts to private GitHub repo telegram-reports-web. KIS balance/performance excluded."

Register-ScheduledTask -TaskName $taskName -InputObject $task -Force | Out-Null

$registered = Get-ScheduledTask -TaskName $taskName
$info = Get-ScheduledTaskInfo -TaskName $taskName
Write-Host "registered $taskName state=$($registered.State) next=$($info.NextRunTime)"

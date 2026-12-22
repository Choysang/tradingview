# Register missing tasks only. An existing operator-defined schedule always takes precedence.
$ErrorActionPreference = 'Stop'
$scriptPath = 'C:\pulse3\run_maintenance.ps1'
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) { throw 'Maintenance runner missing' }
foreach ($mode in 'Cold', 'Weekly') {
    $task = if ($mode -eq 'Cold') { 'Pulse3ColdStorage' } else { 'Pulse3Maintenance' }
    if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) { continue }
    $trigger = if ($mode -eq 'Cold') {
        New-ScheduledTaskTrigger -Daily -At '04:10'
    } else {
        New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At '03:00'
    }
    $action = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File $scriptPath -Mode $mode"
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 1) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Settings $settings -User SYSTEM -RunLevel Highest | Out-Null
}

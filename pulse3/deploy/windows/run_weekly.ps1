# pulse3 weekly research refresh (scheduled task Pulse3Weekly, Saturday 09:00 Asia/Shanghai).
# Re-runs the playbook and factor-lab catalog (52 playbooks + 6 factors) on the data of the week, so the playbook
# board, the factor tests and the exit studies are never older than a week. No network request.
. C:\pulse3\pulse3_env.ps1
Set-Location "$root\app"
$py = "$root\app\.venv\Scripts\python.exe"
$cst = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTime]::UtcNow, 'China Standard Time')
$day = $cst.ToString('yyyy-MM-dd')
# The run key is the Saturday of this week: 52 playbooks + 6 factors take about 9 hours, so a Saturday run can hit the task limit.
# The Sunday trigger reruns with the same key; items already done return their existing job (nothing runs twice), only the rest run.
$sat = $cst.Date.AddDays(-(([int]$cst.DayOfWeek + 1) % 7)).ToString('yyyy-MM-dd')
$log = "$root\logs\weekly_$day.log"
Add-Content $log "== $(Get-Date -Format s) ext-b-run key=weekly-$sat"
& $py -u -m pulse.workers.research ext-b-run --key "weekly-$sat" *>> $log
if ($LASTEXITCODE -ne 0) { Add-Content $log "!! ext-b-run failed exit $LASTEXITCODE" }
Add-Content $log "== $(Get-Date -Format s) done"

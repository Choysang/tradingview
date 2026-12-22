# pulse3 24x7 automated self-patrol & self-healing watchdog (scheduled task Pulse3Patrol, every 30 minutes).
# 1. Verifies Pulse3Api (8200 /healthz) and Pulse3Caddy (443); auto-restarts them if down.
# 2. Captures disk space, recent 30m Caddy 502 count, and all Pulse3* scheduled task states.
# 3. Invokes `python -u -m pulse.workers.nexus patrol --host-json ...` to verify data freshness,
#    auto-prewarm missing caches / offline intel if needed, and persist an audit record to `ops.patrol_run`.
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'Continue'
. C:\pulse3\pulse3_env.ps1
Set-Location "$root\app"
$py = "$root\app\.venv\Scripts\python.exe"
$cst = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTime]::UtcNow, 'China Standard Time')
$day = $cst.ToString('yyyy-MM-dd')
$log = "$root\logs\patrol_$day.log"
$hostJson = "$root\var\patrol_host_latest.json"

Add-Content $log "== $(Get-Date -Format s) patrol start"
$externalActions = New-Object System.Collections.Generic.List[string]

# 1. Probe Pulse3Api healthz (3 consecutive attempts, 10s timeout each) so a brief CPU spike never kills a healthy API
$apiOk = $false
for ($try = 1; $try -le 3; $try++) {
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8200/healthz' -TimeoutSec 10
        if ($resp.StatusCode -eq 200) { $apiOk = $true; break }
    } catch { $apiOk = $false }
    if ($try -lt 3) { Start-Sleep -Seconds 3 }
}

if (-not $apiOk) {
    Add-Content $log "!! Pulse3Api healthz failed; attempting auto-restart"
    $p = Get-NetTCPConnection -LocalPort 8200 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($p) { Stop-Process -Id $p.OwningProcess -Force -ErrorAction SilentlyContinue; Start-Sleep -Seconds 2 }
    Start-ScheduledTask -TaskName Pulse3Api -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 4
    $externalActions.Add('auto_restart_Pulse3Api')
}

# 2. Probe Pulse3Caddy on 443 & auto-restart if not listening
$caddyListen = Get-NetTCPConnection -LocalPort 443 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $caddyListen) {
    Add-Content $log "!! Pulse3Caddy port 443 down; attempting auto-restart"
    Start-ScheduledTask -TaskName Pulse3Caddy -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 3
    $externalActions.Add('auto_restart_Pulse3Caddy')
}

# 3. Collect host metrics (disk free GB & recent 30m Caddy 502 count)
$drive = Get-PSDrive -Name C -ErrorAction SilentlyContinue
$freeGb = if ($drive) { [math]::Round($drive.Free / 1GB, 2) } else { $null }
$cutoffEpoch = [DateTimeOffset]::UtcNow.AddMinutes(-30).ToUnixTimeSeconds()
$recent502 = 0
$caddyLog = "$root\logs\caddy.log"
if (Test-Path $caddyLog) {
    foreach ($line in (Get-Content $caddyLog -Tail 150 -ErrorAction SilentlyContinue)) {
        if ($line -match '"status":502') {
            if ($line -match '"ts":(\d+)') {
                if ([int64]$matches[1] -ge $cutoffEpoch) { $recent502++ }
            }
        }
    }
}

# 4. Snapshot all core Pulse3 scheduled tasks
$managed = @(
    'Pulse3Api','Pulse3Caddy','Pulse3Patrol',
    'Pulse3AllAMarket','Pulse3IntradayRecord','Pulse3ExtRecord','Pulse3NewsRecord','Pulse3Tape',
    'Pulse3NexusIntel','Pulse3NexusArena','Pulse3ColdStorage','Pulse3Maintenance','Pulse3HithinkDaily','Pulse3HithinkWeekly',
    'Pulse3RefdataDaily','Pulse3RefdataWeekly','Pulse3Daily','Pulse3ForwardLog','Pulse3Weekly','Pulse3Jobs'
)
$taskRows = @()
foreach ($tn in $managed) {
    $t = Get-ScheduledTask -TaskName $tn -ErrorAction SilentlyContinue
    if (-not $t) { continue }
    $info = Get-ScheduledTaskInfo -TaskName $tn -ErrorAction SilentlyContinue
    $lastRunStr = if ($info -and $info.LastRunTime -and $info.LastRunTime.Year -gt 2000) { $info.LastRunTime.ToString('yyyy-MM-dd HH:mm') } else { $null }
    $nextRunStr = if ($info -and $info.NextRunTime -and $info.NextRunTime.Year -gt 2000) { $info.NextRunTime.ToString('yyyy-MM-dd HH:mm') } else { $null }
    $taskRows += [ordered]@{
        name        = $t.TaskName
        state       = "$($t.State)"
        last_result = if ($info) { [int64]$info.LastTaskResult } else { $null }
        last_run    = $lastRunStr
        next_run    = $nextRunStr
        limit       = "$($t.Settings.ExecutionTimeLimit)"
    }
}

$storage = "$root\var\lake\cold-storage.json"
$daysToReserve = $null
if (Test-Path -LiteralPath $storage -PathType Leaf) {
    $sample = Get-Content -LiteralPath $storage -Raw | ConvertFrom-Json
    if ($sample.measured_at -gt [DateTimeOffset]::UtcNow.AddHours(-48).ToUnixTimeSeconds()) {
        $daysToReserve = $sample.days_to_reserve
    }
}
$payload = [ordered]@{
    host             = [ordered]@{
        disk_free_gb     = $freeGb
        days_to_reserve  = $daysToReserve
        recent_502_count = $recent502
        api_healthz_ok   = $apiOk
    }
    tasks            = $taskRows
    external_actions = @($externalActions)
}
$jsonText = $payload | ConvertTo-Json -Depth 6
[System.IO.File]::WriteAllText($hostJson, $jsonText, [System.Text.UTF8Encoding]::new($false))

# 5. Execute Python closed-loop patrol & persist into ops.patrol_run
& $py -u -m pulse.workers.nexus patrol --host-json $hostJson *>> $log
$rc = $LASTEXITCODE
Add-Content $log "== $(Get-Date -Format s) patrol done exit=$rc"
exit $rc

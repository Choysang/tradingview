# Deploy a pulse3 bundle uploaded to C:\pulse3\incoming\<round>\ (app.zip, optional pulse.dump, lake.zip).
#   powershell -File C:\pulse3\deploy_app.ps1 -Round r1 [-RestoreDb] [-RestoreLake]
# Backs up the previous app to C:\pulse3\backup\<round>\ first and refuses if that backup exists.
# Never touches C:\pulse (the old system); retire_legacy.ps1 is the only script that does.
param([Parameter(Mandatory)][string]$Round, [switch]$RestoreDb, [switch]$RestoreLake)
$ErrorActionPreference = 'Stop'
# Native tools (uv, pg_restore) write progress to stderr; PS 5.1 would turn that into a terminating error.
function Native([scriptblock]$b) { $ErrorActionPreference = 'Continue'; & $b 2>&1 | ForEach-Object { "$_" }; return $LASTEXITCODE }
. C:\pulse3\pulse3_env.ps1
if ($Round -notmatch '^[a-zA-Z0-9][a-zA-Z0-9_-]{0,99}$') { throw 'Invalid deployment round' }
$in = "$root\incoming\$Round"
$bk = "$root\backup\$Round"
foreach ($dir in @($root, "$root\backup", "$root\incoming", $in, "$root\app")) {
    if ((Test-Path -LiteralPath $dir) -and ((Get-Item -LiteralPath $dir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Deployment paths must be local directories without junctions'
    }
}
if (-not (Test-Path -LiteralPath "$in\app.zip" -PathType Leaf)) { throw 'Missing deployment archive' }
if (Test-Path $bk) { throw "backup $bk exists; choose a new round name" }
New-Item -ItemType Directory -Force $bk | Out-Null
if (Test-Path -LiteralPath "$root\app") {
    # Copy-Item -Recurse -Exclude can descend into excluded directories in Windows PowerShell.
    & robocopy.exe "$root\app" "$bk\app" /E /XJ /R:1 /W:1 /XD .venv __pycache__ .pytest_cache .ruff_cache node_modules /NFL /NDL /NJH /NJS
    if ($LASTEXITCODE -ge 8 -or (Test-Path -LiteralPath "$bk\app\.venv")) { throw 'Incomplete app backup' }
}

$resumeRecorders = @()
foreach ($rec in @('Pulse3NewsRecord','Pulse3IntradayRecord','Pulse3ExtRecord')) {
    $rt = Get-ScheduledTask -TaskName $rec -ErrorAction SilentlyContinue
    if ($rt -and $rt.State -eq 'Running') {
        $resumeRecorders += $rec
        Stop-ScheduledTask -TaskName $rec -ErrorAction SilentlyContinue
    }
}
Get-ScheduledTask -TaskName Pulse3Api -ErrorAction SilentlyContinue | Stop-ScheduledTask
$p = Get-NetTCPConnection -LocalPort 8200 -State Listen -ErrorAction SilentlyContinue | Select -First 1
if ($p) { Stop-Process -Id $p.OwningProcess -Force }
# Release any remaining python.exe locked inside .venv so Windows uv sync never hits os error 5
Get-Process python -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$root\app\.venv*" } | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

$venv = "$root\app\.venv"
if (Test-Path "$root\app") { Get-ChildItem "$root\app" -Exclude '.venv' | Remove-Item -Recurse -Force }
Expand-Archive "$in\app.zip" -DestinationPath "$root\app" -Force
Set-Location "$root\app"
# Own copies of uv and the interpreter live under C:\pulse3\tools (#203); the one-time copy from the old install is done, nothing is read from it.
if (-not (Test-Path $uv) -or -not (Test-Path $basepy)) { throw "uv or the interpreter is missing under $tools (pulse3_env.ps1 no longer falls back to the old install)" }
$rc = Native { & $uv sync --frozen --no-dev --python $basepy }
if ($rc[-1] -ne 0) { throw "uv sync failed" }

$bin = "$root\pg18\pgsql\bin"
$env:PGPASSWORD = $pw
if ($RestoreDb) {
    & "$bin\psql.exe" -h 127.0.0.1 -p 55432 -U postgres -tAc "select 1 from pg_database where datname='pulse'" | Out-String | ForEach-Object {
        if ($_.Trim() -eq '1') { throw "database pulse already exists; refusing to overwrite" } }
    $rc = Native { & "$bin\createdb.exe" -h 127.0.0.1 -p 55432 -U postgres pulse }
    if ($rc[-1] -ne 0) { throw "createdb failed" }
    $rc = Native { & "$bin\pg_restore.exe" -h 127.0.0.1 -p 55432 -U postgres -d pulse --no-owner -j 2 "$in\pulse.dump" }
    if ($rc[-1] -ne 0) { throw "pg_restore failed" }
}
if ($RestoreLake) {
    if ((Test-Path "$root\var\lake\catalog.sqlite3")) { throw "lake already present; refusing to overwrite" }
    Expand-Archive "$in\lake.zip" -DestinationPath "$root\var\lake" -Force
}
$rc = Native { & "$root\app\.venv\Scripts\python.exe" -m pulse.adapters.postgres.migrate }
if ($rc[-1] -ne 0) { throw "migrate failed" }
# Legacy experiment ledger (batch 3, lab lane): idempotent; exits 2 when the frozen file does not match its manifest hash.
$rc = Native { & "$root\app\.venv\Scripts\python.exe" -m pulse.workers.lab import-ledger }
if ($rc[-1] -ne 0) { throw "ledger import failed" }
Remove-Item Env:PGPASSWORD

Copy-Item "$root\app\deploy\windows\deploy_app.ps1", "$root\app\deploy\windows\run_api.ps1", "$root\app\deploy\windows\run_daily.ps1", "$root\app\deploy\windows\run_intraday_import.ps1", "$root\app\deploy\windows\run_news_import.ps1", "$root\app\deploy\windows\run_fwdlog.ps1", "$root\app\deploy\windows\run_e101_plan.ps1", "$root\app\deploy\windows\run_jobs.ps1", "$root\app\deploy\windows\run_tape.ps1", "$root\app\deploy\windows\run_weekly.ps1", "$root\app\deploy\windows\set_openai_key.ps1", "$root\app\deploy\windows\set_gemini_key.ps1", "$root\app\deploy\windows\set_hithink_key.ps1", "$root\app\deploy\windows\cutover.ps1", "$root\app\deploy\windows\run_intraday_record.ps1", "$root\app\deploy\windows\run_ext_record.ps1", "$root\app\deploy\windows\run_news_record.ps1", "$root\app\deploy\windows\run_refdata.ps1", "$root\app\deploy\windows\run_hithink.ps1", "$root\app\deploy\windows\run_sync_jobs.ps1", "$root\app\deploy\windows\refdata_switch.ps1", "$root\app\deploy\windows\retire_legacy.ps1", "$root\app\deploy\windows\run_nexus_intel.ps1", "$root\app\deploy\windows\run_patrol.ps1", "$root\app\deploy\windows\run_all_a_market.ps1", "$root\app\deploy\windows\pulse3_env.ps1" $root -Force
Copy-Item -LiteralPath "$root\app\deploy\windows\run_maintenance.ps1" -Destination $root -Force
& "$root\app\deploy\windows\install_maintenance.ps1"
$ps = 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'
if (-not (Get-ScheduledTask -TaskName Pulse3Api -ErrorAction SilentlyContinue)) {
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_api.ps1"
    $t = New-ScheduledTaskTrigger -AtStartup
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName Pulse3Api -Action $a -Trigger $t -Settings $s -User SYSTEM -RunLevel Highest | Out-Null
}
if (-not (Get-ScheduledTask -TaskName Pulse3Daily -ErrorAction SilentlyContinue)) {
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_daily.ps1"
    $t = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 18:10
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 3) -StartWhenAvailable
    Register-ScheduledTask -TaskName Pulse3Daily -Action $a -Trigger $t -Settings $s -User SYSTEM -RunLevel Highest | Out-Null
}
# Legacy recorder imports (BF live lane): the old system records, pulse3 reads. Registered once; re-running the deploy keeps them.
if (-not (Get-ScheduledTask -TaskName Pulse3IntradayImport -ErrorAction SilentlyContinue)) {
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_intraday_import.ps1"
    $t = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 15:45
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 1) -StartWhenAvailable
    Register-ScheduledTask -TaskName Pulse3IntradayImport -Action $a -Trigger $t -Settings $s -User SYSTEM -RunLevel Highest | Out-Null
}
if (-not (Get-ScheduledTask -TaskName Pulse3NewsImport -ErrorAction SilentlyContinue)) {
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_news_import.ps1"
    $t = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 08:00
    $t.Repetition = (New-ScheduledTaskTrigger -Once -At 08:00 -RepetitionInterval (New-TimeSpan -Minutes 10) -RepetitionDuration (New-TimeSpan -Hours 14)).Repetition   # 08:00-22:00 every 10 min
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 9) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName Pulse3NewsImport -Action $a -Trigger $t -Settings $s -User SYSTEM -RunLevel Highest | Out-Null
}
# Forward experiment logs (batch 3, fwdlog lane): after the old recorder finished the session.
if (-not (Get-ScheduledTask -TaskName Pulse3ForwardLog -ErrorAction SilentlyContinue)) {
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_fwdlog.ps1"
    $t = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 16:45
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 1) -StartWhenAvailable
    Register-ScheduledTask -TaskName Pulse3ForwardLog -Action $a -Trigger $t -Settings $s -User SYSTEM -RunLevel Highest | Out-Null
}
# Public HTTPS front (Caddy, 443 -> 8200). Registered only; it starts at boot or when started by hand, after the login gate is live.
if (-not (Get-ScheduledTask -TaskName Pulse3Caddy -ErrorAction SilentlyContinue)) {
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_caddy.ps1"
    $t = New-ScheduledTaskTrigger -AtStartup
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName Pulse3Caddy -Action $a -Trigger $t -Settings $s -User SYSTEM -RunLevel Highest | Out-Null
}
Copy-Item "$root\app\deploy\windows\Caddyfile" "$root\Caddyfile" -Force
if ((Get-ScheduledTask -TaskName Pulse3Caddy).State -eq 'Running') { Get-Process caddy -ErrorAction SilentlyContinue | Stop-Process -Force }   # run_caddy.ps1 restarts it on the new Caddyfile
# E101 plan reports (recorded only): R report before the open, D0 report before the close; exit 3 (no release that day) is mapped to 0, exit 4 (bars not ready) is retried.
foreach ($pt in @(@{ Name = 'Pulse3E101PlanR'; Kind = 'r'; At = '09:00' }, @{ Name = 'Pulse3E101PlanD0'; Kind = 'd0'; At = '14:30' })) {
    if (-not (Get-ScheduledTask -TaskName $pt.Name -ErrorAction SilentlyContinue)) {
        $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_e101_plan.ps1 -Kind $($pt.Kind)"
        $t = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At $pt.At
        $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 50) -MultipleInstances IgnoreNew -StartWhenAvailable
        Register-ScheduledTask -TaskName $pt.Name -Action $a -Trigger $t -Settings $s -User SYSTEM -RunLevel Highest | Out-Null
    }
}
# Queued-job runner: every 5 minutes, all day (web commands only enqueue).
if (-not (Get-ScheduledTask -TaskName Pulse3Jobs -ErrorAction SilentlyContinue)) {
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_jobs.ps1"
    $t = New-ScheduledTaskTrigger -Once -At 00:00 -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Days 3650)
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew -StartWhenAvailable
    Register-ScheduledTask -TaskName Pulse3Jobs -Action $a -Trigger $t -Settings $s -User SYSTEM -RunLevel Highest | Out-Null
}
# Intraday tape: weekdays every 5 minutes 09:30-15:05.
if (-not (Get-ScheduledTask -TaskName Pulse3Tape -ErrorAction SilentlyContinue)) {
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_tape.ps1"
    $t = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 09:30
    $t.Repetition = (New-ScheduledTaskTrigger -Once -At 09:30 -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration (New-TimeSpan -Minutes 335)).Repetition
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 4) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName Pulse3Tape -Action $a -Trigger $t -Settings $s -User SYSTEM -RunLevel Highest | Out-Null
}
# Weekly research refresh: Saturday 09:00, resumed Sunday 09:00 with the same weekly key (52 playbooks + 6 factors take ~9h;
# on 2026-11-28 the run was killed after 26 items). 12h limit; the Sunday run only executes items the Saturday run did not finish.
$ws = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 12) -MultipleInstances IgnoreNew -StartWhenAvailable
$wt = @((New-ScheduledTaskTrigger -Weekly -DaysOfWeek Saturday -At 09:00), (New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At 09:00))
if (-not (Get-ScheduledTask -TaskName Pulse3Weekly -ErrorAction SilentlyContinue)) {
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_weekly.ps1"
    Register-ScheduledTask -TaskName Pulse3Weekly -Action $a -Trigger $wt -Settings $ws -User SYSTEM -RunLevel Highest | Out-Null
} else {
    Set-ScheduledTask -TaskName Pulse3Weekly -Trigger $wt -Settings $ws | Out-Null
}
# Nexus 2026 live intelligence cross-verification & RAPTOR real-time tilts: daily 08:30-22:00 every 10 minutes (<= 1 req/s/host).
if (-not (Get-ScheduledTask -TaskName Pulse3NexusIntel -ErrorAction SilentlyContinue)) {
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_nexus_intel.ps1 -Mode intel"
    $t = New-ScheduledTaskTrigger -Daily -At 08:30
    $t.Repetition = (New-ScheduledTaskTrigger -Once -At 08:30 -RepetitionInterval (New-TimeSpan -Minutes 10) -RepetitionDuration (New-TimeSpan -Hours 13 -Minutes 30)).Repetition
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 8) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName Pulse3NexusIntel -Action $a -Trigger $t -Settings $s -User SYSTEM -RunLevel Highest | Out-Null
}
# Nexus 2026 empirical Swiss-Glicko2 Arena, AlphaPROBE discovery & workbench cache prewarm: weekdays 20:35 + Saturday 08:30.
if (-not (Get-ScheduledTask -TaskName Pulse3NexusArena -ErrorAction SilentlyContinue)) {
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_nexus_intel.ps1 -Mode arena"
    $t1 = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 20:35
    $t2 = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Saturday -At 08:30
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew -StartWhenAvailable
    Register-ScheduledTask -TaskName Pulse3NexusArena -Action $a -Trigger @($t1, $t2) -Settings $s -User SYSTEM -RunLevel Highest | Out-Null
}
# 24x7 self-patrol & self-healing watchdog: every 30 minutes all day.
if (-not (Get-ScheduledTask -TaskName Pulse3Patrol -ErrorAction SilentlyContinue)) {
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_patrol.ps1"
    $t = New-ScheduledTaskTrigger -Once -At 00:00 -RepetitionInterval (New-TimeSpan -Minutes 30) -RepetitionDuration (New-TimeSpan -Days 3650)
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew -StartWhenAvailable
    Register-ScheduledTask -TaskName Pulse3Patrol -Action $a -Trigger $t -Settings $s -User SYSTEM -RunLevel Highest | Out-Null
}
# Full-A 5,500+ real-time market breadth & 6 major indices: weekdays 09:25-15:10 every 3 minutes (skips lunch break inside script; <=1 req/s Sina MoneyCenter).
$allATrig = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 09:25
$allATrig.Repetition = (New-ScheduledTaskTrigger -Once -At 09:25 -RepetitionInterval (New-TimeSpan -Minutes 3) -RepetitionDuration (New-TimeSpan -Minutes 345)).Repetition
$allASet = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 6) -MultipleInstances IgnoreNew
if (-not (Get-ScheduledTask -TaskName Pulse3AllAMarket -ErrorAction SilentlyContinue)) {
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -ExecutionPolicy Bypass -File $root\run_all_a_market.ps1"
    Register-ScheduledTask -TaskName Pulse3AllAMarket -Action $a -Trigger $allATrig -Settings $allASet -User SYSTEM -RunLevel Highest | Out-Null
} else {
    Set-ScheduledTask -TaskName Pulse3AllAMarket -Trigger $allATrig -Settings $allASet | Out-Null
}
Start-ScheduledTask -TaskName Pulse3Api
foreach ($rec in $resumeRecorders) { Start-ScheduledTask -TaskName $rec -ErrorAction SilentlyContinue }
Write-Output "deployed $Round"

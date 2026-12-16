# pulse3 after-close pipeline (scheduled task Pulse3Daily, weekdays 18:10 Asia/Shanghai).
# Order: legacy warehouse increment (old system keeps writing it; skipped once it is retired, see $retired) -> live raw daily + announcements ->
# intelligence (news, claims, seats) -> analysis release. Each step logs and a failure stops the release build,
# so no new READY release is built on incomplete inputs.
# -SkipRawDownload: a catch-up rerun on the same day after the raw daily bars were already downloaded (for example after the research
# bars were refreshed late); every other step runs as usual, and no second full pass of requests goes to Sina.
param([switch]$SkipRawDownload)
. C:\pulse3\pulse3_env.ps1
Set-Location "$root\app"
$py = "$root\app\.venv\Scripts\python.exe"
$log = "$root\logs\daily_$(Get-Date -Format yyyy-MM-dd).log"
function Step($name, [string[]]$argv, [int[]]$noopCodes = @()) {
    Add-Content $log "== $(Get-Date -Format s) $name"
    & $py @argv *>> $log
    # Some workers exit 3 for "nothing to do" (E100 switch_off / nothing_due, forward catch-up already appended): logged as a no-op, not a failure.
    if ($LASTEXITCODE -ne 0 -and $noopCodes -contains $LASTEXITCODE) { Add-Content $log "-- $name no-op (exit ${LASTEXITCODE}: nothing to do)"; return $true }
    if ($LASTEXITCODE -ne 0) { Add-Content $log "!! $name failed exit $LASTEXITCODE"; return $false }
    return $true
}
# The research snapshot is exactly the imported window (not merged with earlier ones): keep it long enough for
# listing age, 250-session features and the chart window.
# 800 calendar days (about 540 sessions): the fusion scorer needs 400 sessions, and 600 days gave only 399 on 2026-11-19
# (holidays), so the daily run refused with history_too_short (BF_FUSION.md).
$since = (Get-Date).AddDays(-800).ToString('yyyy-MM-dd')
if ($retired) {
    # The old warehouse is archived (retire_legacy.ps1): there is nothing to import. Research bars, index bars, boards and caps come from
    # the native datasets that run_refdata.ps1 daily keeps current (weekdays 16:30), and every step below reads them through
    # PULSE_REFDATA_SOURCE (fusion daily, outcomes, fundflow, the release build). Without 'native' there is no data source at all.
    if ($env:PULSE_REFDATA_SOURCE -ne 'native') { Add-Content $log '!! the old system is retired but PULSE_REFDATA_SOURCE is not native: no research data source, stopping'; exit 1 }
    Add-Content $log '-- legacy-import skipped: the old system is retired; research data comes from the native refdata datasets'
    $rlog = "$root\logs\refdata_daily_$(Get-Date -Format yyyy-MM-dd).log"
    if (-not (Test-Path $rlog) -or -not (Select-String -Path $rlog -Pattern 'adjusted-refresh exit 0' -Quiet)) {
        Add-Content $log "!! no successful 'adjusted-refresh' of refdata daily in ${rlog}: today's native research bars may be missing, the results below may rest on the previous session"
    }
    $ok = $true
    $imported = $true
} else {
    $ok = Step 'legacy-import' @('-m', 'pulse.workers.ingest', 'legacy-import', '--since', $since)
    $imported = $ok   # the fusion scorer needs only the research snapshot, not the release below
    # With the native reference data on (refdata_switch.ps1), the research inputs come from pulse3's own datasets: a failed legacy
    # import is logged but no longer stops the build.
    if ($env:PULSE_REFDATA_SOURCE -eq 'native' -and -not $ok) { Add-Content $log '-- legacy-import failed; native reference data is on, continuing'; $ok = $true; $imported = $true }
}
# Raw (execution-grade) daily bars for the whole universe: ~3,200 Sina requests at 1 request/s (about an hour).
# Without them the new research session has no raw closes and the build refuses (RawCoverageMissing).
$rawExit = 0
if ($SkipRawDownload) { Add-Content $log '-- live-daily-universe skipped (-SkipRawDownload): the raw bars of today were downloaded by an earlier run' }
elseif ($ok) { $ok = Step 'live-daily-universe' @('-m', 'pulse.workers.ingest', 'live-daily', '--universe', '--source', 'sina', '--count', '10'); $rawExit = $LASTEXITCODE }
if ($ok -and -not $cutover) { $null = Step 'intel-news' @('-m', 'pulse.workers.intel', 'news', '--source', 'both', '--pages', '2') }
# Claims and seats do not need the raw bars: on 2026-11-25 a Sina reset (live-daily-universe exit 3) skipped the seats and broke the LHB comparison.
if ($imported) { $null = Step 'intel-claims' @('-m', 'pulse.workers.intel', 'claims') }
if ($imported) { $null = Step 'intel-seats' @('-m', 'pulse.workers.intel', 'seats', '--days', '2') }
$buildExit = 0
if ($ok) { $ok = Step 'analysis-daily' @('-m', 'pulse.workers.analysis', 'daily'); $buildExit = $LASTEXITCODE }
# A source timeout (exit 3) on 2026-11-20 skipped every later step: retry the build once after 10 minutes (the build itself refuses
# when raw closes are missing). The exit codes are kept per step: the claims and seats steps run in between, so on 2026-11-26
# $LASTEXITCODE was theirs (0), an unreachable Sina (live-daily-universe exit 3) skipped the retry and no release was built.
if ($imported -and -not $ok -and 3 -in @($rawExit, $buildExit)) { Start-Sleep -Seconds 600; $ok = Step 'analysis-daily-retry' @('-m', 'pulse.workers.analysis', 'daily') }
# M5-E04 forward record: settle the previous session and decide the next one from the release just published.
if ($ok) { $null = Step 'forward-daily' @('-m', 'pulse.workers.forward', 'daily') }
# Backfill #169: rank IC / top-decile excess of every published ranking whose horizon is now observed (gross, append-only; pending horizons stay pending).
if ($ok) { $null = Step 'forward-monitor' @('-m', 'pulse.workers.forward', 'monitor') }
# Legacy #135: after-close summary of the release just published (once per release; nothing new if rerun).
if ($ok) { $null = Step 'daily-report' @('-m', 'pulse.workers.alerts', 'daily-report') }
# Ranking outcomes (#12/#94 track record): resolve published rankings whose horizon is now observed (append-only).
if ($imported) { $null = Step 'outcomes' @('-m', 'pulse.workers.analysis', 'outcomes') }
# Calendar (#114/#115): Eastmoney financial calendar, <= 1 request/s, a few requests; events derived from announcement
# titles; index-futures and option expiries for this month and the next.
$null = Step 'calendar-sync' @('-m', 'pulse.workers.alerts', 'calendar-sync', '--days', '60')
$null = Step 'calendar-derive' @('-m', 'pulse.workers.alerts', 'calendar-derive')
# The old system's calendar store as a declared pulse3 source (read by the fwdlog M3 catalyst rule while PULSE_CATALYST_SOURCE is legacy).
# Once retired the store is a frozen copy that run_fwdlog.ps1 imports; the M3 catalyst reads pulse3's own calendar (native).
if ($retired) { Add-Content $log '-- calendar-legacy skipped: the old calendar store is frozen (var\legacy_calendar), run_fwdlog.ps1 imports it; M3 reads the native calendar' }
else { $null = Step 'calendar-legacy' @('-m', 'pulse.workers.fillm', 'import-calendar') }
$cst = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTime]::UtcNow, 'China Standard Time')
foreach ($m in @($cst, $cst.AddMonths(1))) { $null = Step "calendar-expiries-$($m.ToString('yyyy-MM'))" @('-m', 'pulse.workers.alerts', 'calendar-expiries', '--year', "$($m.Year)", '--month', "$($m.Month)") }
# Fund flow of the focus set (plan instruments + holdings, at most 60 codes; the old system does not crawl it).
# Guba samples (#136): the old news recorder sampled them; after the cutover pulse3 samples the focus set itself (same volume).
if ($cutover) { $null = Step 'community' @('-m', 'pulse.workers.intel', 'community', '--focus', '60') }
if ($imported) { $null = Step 'fundflow' @('-m', 'pulse.workers.intel', 'fundflow', '--focus', '60') }
# Fusion main book (batch 3, E012/E022 static40_safe + books E036/E040/E065/E068/E081/E085): last, about 13 CPU minutes.
if ($imported) { $null = Step 'fusion-daily' @('-m', 'pulse.workers.fusion', 'daily') }
# Factor series (#37/#80) for completed factor experiments that lack one; executed by Pulse3Jobs.
$null = Step 'fillr-factor-series' @('-m', 'pulse.workers.fillr', 'enqueue-factor-series')
# E100 live web-search LLM judgement with gpt-6-luna (paid, pre-registered; E092 is closed; caps and the 20-day stop are in the worker). Needs the fusion scores of today, so it runs after fusion-daily; asks nothing unless the switch file C:\pulse3\var\llm_live.enabled exists.
$day = $cst.ToString('yyyy-MM-dd')   # the China-time trading day of this run ($cst above), as run_fwdlog.ps1 passes it
if ($imported) { $null = Step 'llm-live-decide' @('-m', 'pulse.workers.llm_live', 'decide', '--experiment', 'E100', '--date', $day) @(3) }
# E100 outcomes: score the answers whose 5-day window has closed (append-only; nothing to do on most days).
if ($imported) { $null = Step 'llm-live-track' @('-m', 'pulse.workers.llm_live', 'track', '--experiment', 'E100', '--today', $day) @(3) }
# Post-daily catchup of forward experiments that depend on today's raw bars, LHB seats, ext ETF snapshots and release (Pulse3ForwardLog at 16:45 ran before Pulse3Daily).
if ($imported) { $null = Step 'fwdlog-catchup' @('-m', 'pulse.workers.fwdlog', 'run', '--date', $day) }
if ($imported) { $null = Step 'batch7-forward-catchup' @('-m', 'pulse.workers.batch7', 'forward', '--date', $day) @(3) }
if ($imported) { $null = Step 'batch8-forward-catchup' @('-m', 'pulse.workers.batch8', 'forward', '--date', $day) @(3) }
if ($imported) { $null = Step 'e101-forward-catchup' @('-m', 'pulse.workers.e101', 'forward', '--date', $day) @(3) }
# Prewarm Top-25 Nexus stock workbench caches & materialize 4-session sentiment pulses for the newly built release.
if ($ok) { $null = Step 'nexus-prewarm' @('-m', 'pulse.workers.nexus', 'prewarm-cache', '--limit', '25') }
Add-Content $log "== $(Get-Date -Format s) done ok=$ok"

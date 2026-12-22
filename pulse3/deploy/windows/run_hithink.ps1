# Tonghuashun (HiThink / Fuyao) local lake sync runner.
# -Mode daily      (weekdays after close, e.g. 16:40 Asia/Shanghai): Market Dumps (10d or auto-full), meta/calendar/IPO/futures-basis,
#                  limit pools/stats/ladder, LHB, abnormal monitor, anomaly analysis, hot lists, auction benchmark/opportunities, news flash,
#                  major index bars, and full-A PIT valuations (~65 requests total, ~90s).
# -Mode weekly     (Saturday morning): THS industry & concept catalog + forward PIT constituents + resumable PIT financials batch.
# -Mode auction    (weekdays 09:26 Asia/Shanghai): call-auction final snapshot (top N codes).
# -Mode full       (manual / first bootstrap): force 10-year full Market Dump daily-k + adjustment-factors + local ratio QFQ.
# -Mode financials (manual / scheduled batch): resumable consolidated PIT financial statements (10 codes/req).
# -Mode backfill   (manual): resumable polite 1-year backfill of historical limit pools, stats, LHB & hot stock lists.
# -Mode recovery   (finite catch-up): verify previously empty sessions against raw bars before publishing.
# Stop switch: create C:\pulse3\switches\hithink.off to pause all calls cleanly (exits 3).
# Exit codes: 0 ok, 1 failure/auth, 2 blocked/rate-limited, 3 unreachable/switch-off.
param(
    [ValidateSet('daily', 'weekly', 'auction', 'full', 'financials', 'backfill', 'recovery')]
    [string]$Mode = 'daily',
    [int]$MaxCodes = 300,
    [int]$MaxDays = 20,
    [int]$MaxSectors = 250,
    [string]$Before
)
. C:\pulse3\pulse3_env.ps1
Set-Location "$root\app"
$py = "$root\app\.venv\Scripts\python.exe"
$cst = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTime]::UtcNow, 'China Standard Time')
$day = $cst.ToString('yyyy-MM-dd')
if ($Mode -in @('daily', 'auction') -and $cst.DayOfWeek -in @([DayOfWeek]::Saturday, [DayOfWeek]::Sunday)) { exit 0 }
$log = "$root\logs\hithink_${Mode}_$day.log"
if ($env:PULSE_HITHINK_OFF_FILE -and (Test-Path $env:PULSE_HITHINK_OFF_FILE)) {
    Add-Content $log "-- $(Get-Date -Format s) skipped: switch file present ($($env:PULSE_HITHINK_OFF_FILE))"
    exit 3
}
if (-not $env:PULSE_HITHINK_KEY_FILE -or -not (Test-Path $env:PULSE_HITHINK_KEY_FILE)) {
    Add-Content $log "!! $(Get-Date -Format s) skipped: PULSE_HITHINK_KEY_FILE missing (run set_hithink_key.ps1)"
    exit 1
}
$final = 0
function Step($name, [string[]]$argv) {
    if ($script:final -eq 2) { Add-Content $log "-- $name skipped: blocked by earlier step"; return }
    Add-Content $log "== $(Get-Date -Format s) $name"
    & $py -m pulse.workers.hithink @argv *>> $log
    $code = $LASTEXITCODE
    Add-Content $log "== $(Get-Date -Format s) $name exit $code"
    if ($code -eq 2 -or ($code -ne 0 -and $script:final -eq 0)) { $script:final = $code }
}
switch ($Mode) {
    'daily' {
        Step 'sync-daily' @('sync-daily', '--mode', 'auto', '--with-valuations')
    }
    'weekly' {
        Step 'sync-sectors' @('sync-sectors', '--tags', 'industry', 'cn_concept', '--max-sectors', "$MaxSectors")
        Step 'sync-financials' @('sync-financials', '--period', 'quarterly', '--limit', '20', '--max-codes', "$MaxCodes")
    }
    'auction' {
        Step 'sync-auction' @('sync-auction', '--stage', 'final', '--top', "$MaxCodes")
    }
    'full' {
        Step 'sync-dumps-full' @('sync-dumps', '--mode', 'full')
        Step 'sync-meta' @('sync-meta')
    }
    'financials' {
        Step 'sync-financials' @('sync-financials', '--period', 'quarterly', '--limit', '20', '--max-codes', "$MaxCodes")
    }
    'backfill' {
        Step 'backfill-history' @('backfill-history', '--max-days', "$MaxDays")
    }
    'recovery' {
        if ($Before -notmatch '^\d{4}-\d{2}-\d{2}$' -or $MaxDays -lt 1 -or $MaxDays -gt 40) { exit 1 }
        if ((Test-Path -LiteralPath "$root\switches\hithink_backfill.off") -or
            (Test-Path -LiteralPath "$root\var\lake\hithink\backfill-pending.jsonl")) {
            Add-Content $log 'Recovery paused. Check the backfill switch and any pending receipts.'
            exit 3
        }
        # Reserve the rest of the shared daily allowance for normal collection.
        $env:PULSE_HITHINK_DAILY_CAP = [Math]::Min(350, [int]$env:PULSE_HITHINK_DAILY_CAP)
        $env:POLARS_MAX_THREADS = '1'
        [Diagnostics.Process]::GetCurrentProcess().PriorityClass = 'BelowNormal'
        Step 'verified-backfill' @('--min-interval', '1.15', 'backfill-history', '--verified', '--before', $Before, '--max-days', "$MaxDays")
    }
}
exit $final

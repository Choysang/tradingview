# pulse3 full-A (5,300+ stocks across Main/ChiNext/STAR/BSE + 6 major indices) market breadth snapshot.
# Runs every 5 minutes during trading hours (09:25-15:10 weekdays) via vip.stock.finance.sina.com.cn (<=1 req/s/host),
# isolated from Tencent qt.gtimg.cn used by Pulse3IntradayRecord.
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'Continue'
. C:\pulse3\pulse3_env.ps1
Set-Location "$root\app"
$py = "$root\app\.venv\Scripts\python.exe"
$cst = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTime]::UtcNow, 'China Standard Time')
if ($cst.DayOfWeek -in @([DayOfWeek]::Saturday, [DayOfWeek]::Sunday)) { exit 0 }
$hhmm = $cst.Hour * 100 + $cst.Minute
# Skip midday market break (11:33-12:57 CST) to preserve Sina quota without stale waste
if ($hhmm -ge 1133 -and $hhmm -le 1257) { exit 0 }
$day = $cst.ToString('yyyy-MM-dd')
$log = "$root\logs\all_a_market_$day.log"
Add-Content $log "== $(Get-Date -Format s) all-a-pulse start"
& $py -u -m pulse.workers.nexus all-a-pulse *>> $log
$rc = $LASTEXITCODE
Add-Content $log "== $(Get-Date -Format s) all-a-pulse done exit=$rc"
exit $rc

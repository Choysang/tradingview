# Weekly database upkeep and a separate daily, bounded pass over immutable lake objects.
param([ValidateSet('Weekly', 'Cold')][string]$Mode = 'Weekly')
$ErrorActionPreference = 'Stop'
. C:\pulse3\pulse3_env.ps1
Set-Location -LiteralPath "$root\app"
$py = "$root\app\.venv\Scripts\python.exe"
$day = Get-Date -Format 'yyyy-MM-dd'
$log = "$root\logs\maintenance_$day.log"
if (Test-Path -LiteralPath "$root\switches\maintenance.off") { exit 3 }
[Diagnostics.Process]::GetCurrentProcess().PriorityClass = 'BelowNormal'
Add-Content -LiteralPath $log -Value "== $(Get-Date -Format s) start $Mode free_MiB=$([int]((Get-PSDrive C).Free/1MB))"
# Native stderr in Windows PowerShell is redirected as ErrorRecord objects. Check each exit explicitly.
$ErrorActionPreference = 'Continue'
if ($Mode -eq 'Cold') {
    & $py -B -m pulse.workers.storage --apply --seconds 1200 --max-files 30000 *>> $log
    $rc = $LASTEXITCODE
} else {
    & $py -m pulse.workers.ingest gc --min-age 86400 *>> $log
    $rc = $LASTEXITCODE
    if ($rc -eq 0) {
        @'
from pulse import config
import psycopg
with psycopg.connect(config.load().dsn, autocommit=True, options="-c lock_timeout=5000") as pg:
    pg.execute("VACUUM (ANALYZE)")
    print("database_mib", pg.execute("SELECT pg_database_size(current_database()) >> 20").fetchone()[0])
'@ | & $py -B - *>> $log
        $rc = $LASTEXITCODE
    }
    if ($rc -eq 0) {
        & compact.exe /c /q "$root\logs\*.log" *>> $log
        $rc = $LASTEXITCODE
    }
}
Add-Content -LiteralPath $log -Value "== $(Get-Date -Format s) done $Mode exit=$rc free_MiB=$([int]((Get-PSDrive C).Free/1MB))"
exit $rc

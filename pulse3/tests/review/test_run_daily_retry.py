"""run_daily.ps1: the build retry after an unreachable source must use the exit code of the step that failed.

On 2026-11-26 Sina reset the connection during live-daily-universe (exit 3). The claims and seats steps ran next and left
$LASTEXITCODE at 0, so the retry that rebuilt the release on 2026-11-25 never ran and no release was published."""
from __future__ import annotations

import re
from pathlib import Path

DAILY = Path(__file__).resolve().parents[2] / "deploy" / "windows" / "run_daily.ps1"


def test_the_build_retry_keeps_the_exit_codes_of_the_raw_download_and_the_build():
    text = DAILY.read_text(encoding="utf-8")
    raw = re.search(r"Step 'live-daily-universe' .*?; \$rawExit = \$LASTEXITCODE \}", text)
    build = re.search(r"Step 'analysis-daily' @\('-m', 'pulse.workers.analysis', 'daily'\); \$buildExit = \$LASTEXITCODE \}", text)
    retry = re.search(r"if \(\$imported -and -not \$ok -and 3 -in @\(\$rawExit, \$buildExit\)\) \{.*Step 'analysis-daily-retry'", text)
    assert raw and build and retry
    assert raw.start() < text.index("Step 'intel-claims'") < build.start() < retry.start()
    assert "-not $ok -and $LASTEXITCODE -eq 3" not in text           # the bare code is the last step's, not the failed one's
    assert text.index("$rawExit = 0") < raw.start() and text.index("$buildExit = 0") < build.start()   # skipped steps count as 0


def test_skip_raw_download_skips_only_the_raw_download():
    text = DAILY.read_text(encoding="utf-8")
    assert re.search(r"^param\(\[switch\]\$SkipRawDownload\)\r?\n\. C:\\pulse3\\pulse3_env\.ps1", text, re.M)   # param() before any statement
    assert re.search(r"if \(\$SkipRawDownload\) \{ Add-Content \$log '-- live-daily-universe skipped[^\n]*\}\r?\nelseif \(\$ok\) \{ \$ok = Step 'live-daily-universe'", text)
    assert text.count("$SkipRawDownload") == 2


def test_run_daily_stays_ascii_for_powershell_5_1():
    assert not re.search(r"[^\x00-\x7f]", DAILY.read_text(encoding="utf-8"))


def test_all_windows_deploy_scripts_parse_cleanly():
    import shutil
    import subprocess

    ps = shutil.which("powershell")
    if not ps:
        return
    scripts_dir = DAILY.parent
    cmd = (
        f"$errs = @(); foreach ($f in Get-ChildItem '{scripts_dir}' -Filter '*.ps1') {{"
        " $e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$null, [ref]$e);"
        " foreach ($x in $e) { $errs += \"$($f.Name):L$($x.Extent.StartLineNumber): $($x.Message)\" }"
        " }; if ($errs.Count -gt 0) { $errs -join \"`n\"; exit 1 }"
    )
    res = subprocess.run([ps, "-NoProfile", "-Command", cmd], capture_output=True, text=True)
    assert res.returncode == 0, f"PowerShell syntax errors:\n{res.stdout}\n{res.stderr}"

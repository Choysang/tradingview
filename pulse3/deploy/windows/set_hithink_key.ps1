# Writes the Tonghuashun (HiThink / Fuyao) API key to pulse3's ACL-restricted secrets folder. Run on the server:
#   ssh -t -i <key> <user>@<server> powershell -NoProfile -ExecutionPolicy Bypass -File C:\pulse3\set_hithink_key.ps1
# The key is typed at a hidden prompt, so it never appears in a command line, history file, or log.
# Plain UTF-8 without a byte order mark, one line. pulse3_env.ps1 exports PULSE_HITHINK_KEY_FILE when present.
param([string]$Path = 'C:\pulse3\secrets\hithink.key')

$ErrorActionPreference = 'Stop'
$secure = Read-Host 'Tonghuashun (Fuyao) API key' -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $key = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr).Trim()
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
}
if (-not $key -or $key -match '[^\x21-\x7E]') {
    throw 'The key is empty or has characters a key cannot have. Nothing was written.'
}
$dir = Split-Path $Path
if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Force $dir | Out-Null }
[IO.File]::WriteAllText($Path, $key, (New-Object Text.UTF8Encoding $false))
$written = [IO.File]::ReadAllBytes($Path).Length
if ($written -ne $key.Length) {
    throw "Length mismatch after write ($written != $($key.Length))."
}
Write-Host "Wrote Tonghuashun API key to $Path ($written bytes)."

# Copies the project to the CardputerZero, builds the .deb there and installs it.
# Usage: .\scripts\deploy.ps1 -Target user@cardputer-ip [-Key path\to\ssh_key]
#    or: $env:AIRKEYS_DEVICE = "user@cardputer-ip"; .\scripts\deploy.ps1
# The device user needs passwordless sudo for apt (or run the install yourself).
param(
    [string]$Target = $env:AIRKEYS_DEVICE,
    [string]$Key = "$env:USERPROFILE\.ssh\cardputer_zero"
)
if (-not $Target) { throw "Give the device as -Target user@host or set AIRKEYS_DEVICE" }
# Not "Stop": the device prints an SSH banner on stderr, which PowerShell 5.1
# would treat as an error. Exit codes are checked instead.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$tmp = Join-Path $env:TEMP "airkeys-zero-src.tar.gz"
Push-Location $root
try {
    # Windows' own bsdtar (Git Bash's GNU tar mangles C:\ paths).
    & "$env:SystemRoot\System32\tar.exe" -czf $tmp --exclude=.git --exclude=dist --exclude=__pycache__ --exclude=screenshot/raw .
    if ($LASTEXITCODE -ne 0) { throw "tar failed" }
} finally { Pop-Location }
$ssh = @("-i", $Key, "-o", "BatchMode=yes")
$out = scp @ssh $tmp "${Target}:/tmp/airkeys-zero-src.tar.gz" 2>&1
if ($LASTEXITCODE -ne 0) { throw "scp failed: $out" }
ssh @ssh $Target "rm -rf ~/airkeys-zero-build && mkdir -p ~/airkeys-zero-build && tar -xzf /tmp/airkeys-zero-src.tar.gz -C ~/airkeys-zero-build && cd ~/airkeys-zero-build && bash scripts/build-deb.sh && sudo apt-get install -y --reinstall ./dist/airkeys-zero_*_all.deb"
if ($LASTEXITCODE -ne 0) { throw "remote build/install failed (exit $LASTEXITCODE)" }

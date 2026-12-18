<#
.SYNOPSIS
  Runs one Cargo command under the heavy-job lock, and prints the end of its output.

.DESCRIPTION
  A shortcut for day-to-day work: `cargo test` and `cargo build` are heavy jobs on this laptop
  (docs/TEST_PLAN.md, section 3). A command that passes its ten-minute hold is stopped and started
  again after a short rest; Cargo keeps what it has compiled.

.EXAMPLE
  scripts\cargo-heavy.ps1 'test -p geeg-protocol'
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)][string]$CargoArgs,
    [int]$Minutes = 10,
    [int]$Resumes = 4,
    [int]$Tail = 40
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'env.ps1')
$logDir = Join-Path $RepoRoot '.heavy\logs'
if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
$slug = ($CargoArgs -replace '[^A-Za-z0-9]+', '-').Trim('-')
if ($slug.Length -gt 40) { $slug = $slug.Substring(0, 40) }
$log = Join-Path $logDir ("{0}-cargo-{1}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'), $slug)

$code = 1
for ($try = 0; $try -le $Resumes; $try++) {
    & (Join-Path $PSScriptRoot 'heavy.ps1') -What "cargo $CargoArgs" -Command "cargo $CargoArgs" -TimeoutMinutes $Minutes -Log $log |
        ForEach-Object { Write-Host $_ }
    $code = $LASTEXITCODE
    if ($code -ne 124 -or $try -eq $Resumes) { break }
    Write-Host 'the hold ran out; resting, then going on'
    Start-Sleep -Seconds 20
}
if (Test-Path -LiteralPath $log) { Get-Content -LiteralPath $log -Tail $Tail }
exit $code

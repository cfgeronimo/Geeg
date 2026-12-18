<#
.SYNOPSIS
  Removes the build output of this workspace's own crates, and nothing else.

.DESCRIPTION
  Cargo keeps a full copy of a crate's build output for every state of its source, and never
  removes the old ones. After a day of work that is several gigabytes, and on 2026-12-18 it
  filled drive C: and stopped a build.

  This removes the output of the workspace's own crates only. The libraries they use stay,
  so the long builds (SQLCipher's OpenSSL takes ten minutes) are not repeated: the next build
  compiles the workspace's crates again, which takes a minute or two.

  It is not `cargo clean`, which would remove everything.

.EXAMPLE
  scripts\prune-target.ps1
#>
[CmdletBinding()]
param(
    # The Cargo program to run. The tests pass a stand-in.
    [string]$Cargo = 'cargo'
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'env.ps1')

Push-Location $RepoRoot
try {
    $metadata = & $Cargo metadata --no-deps --format-version 1 | ConvertFrom-Json
    $names = @($metadata.packages | ForEach-Object { $_.name })
    if ($names.Count -eq 0) { throw 'cargo metadata named no package of this workspace' }
    $arguments = @('clean') + ($names | ForEach-Object { '-p'; $_ })
    $before = (Get-PSDrive C).Free
    # Cargo writes its summary ("Removed 1084 files") to the error stream. Under 'Stop', Windows
    # PowerShell turns such a line into an error that ends the script, so a clean that worked
    # looked like a failure. This one call runs under 'Continue'; the exit code says how it went.
    $lines = @(& { $ErrorActionPreference = 'Continue'; & $Cargo @arguments 2>&1 | ForEach-Object { "$_".Trim() } })
    $code = $LASTEXITCODE
    $lines | Where-Object { $_ -match 'Removed' }
    if ($code -ne 0) { throw "cargo clean ended with exit code ${code}: $($lines -join ' / ')" }
    $freed = [math]::Round(((Get-PSDrive C).Free - $before) / 1GB, 1)
    "Freed $freed GB. C: has $([math]::Round((Get-PSDrive C).Free / 1GB, 1)) GB free."
}
finally {
    Pop-Location
}

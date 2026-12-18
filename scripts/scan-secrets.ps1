<#
.SYNOPSIS
  Refuses a tree that holds a string shaped like a provider key, or a file named like one of the
  0.5 line's credential files (docs/TEST_PLAN.md, section 2).

.DESCRIPTION
  It looks at every file git tracks or would add: tracked, staged, and untracked files that are
  not ignored. Binary files are skipped. A key that is found is never printed, only where it is.

  Exit codes: 0 nothing found; 1 something found; 2 the folder is not a git repository.
#>
[CmdletBinding()]
param(
    [string]$Root = ''
)

$ErrorActionPreference = 'Stop'
if (-not $Root) { $Root = Split-Path -Parent $PSScriptRoot }

# Names the 0.5 code uses for credentials. Phase 2 reads none of them and uses none of them.
$forbiddenNames = @(
    'keys.json', 'paid_keys.json', 'admin.token', 'agent-test.token', 'laptop.json',
    'discord.json', 'webgate_tokens.json', 'worker.json', 'geeg_workers', 'key.dat'
)

# Each pattern starts at a boundary, so "task-..." and "risk-..." are not read as "sk-...".
$patterns = [ordered]@{
    'Anthropic key'     = '(?<![A-Za-z0-9])sk-ant-[A-Za-z0-9_\-]{16,}'
    'provider key'      = '(?<![A-Za-z0-9])sk-[A-Za-z0-9_\-]{24,}'
    'Groq key'          = '(?<![A-Za-z0-9])gsk_[A-Za-z0-9]{32,}'
    'Google key'        = '(?<![A-Za-z0-9])AIza[0-9A-Za-z_\-]{35}'
    'GitHub token'      = '(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{36,}'
}

$listed = & cmd.exe /d /c "git -C `"$Root`" -c core.quotepath=off ls-files --cached --others --exclude-standard 2>nul"
if ($LASTEXITCODE -ne 0) {
    Write-Output "scan-secrets: $Root is not a git repository"
    exit 2
}
$files = @($listed | Where-Object { $_ } | Sort-Object -Unique)

$findings = New-Object System.Collections.Generic.List[string]
$scanned = 0
foreach ($rel in $files) {
    foreach ($segment in ($rel -split '[\\/]')) {
        if ($forbiddenNames -contains $segment.ToLowerInvariant()) {
            $findings.Add("${rel}: named like a 0.5 credential file ($segment)")
            break
        }
    }
    $path = Join-Path $Root $rel
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { continue }
    if ((Get-Item -LiteralPath $path).Length -gt 5MB) { continue }
    $bytes = [IO.File]::ReadAllBytes($path)
    $head = [Math]::Min($bytes.Length, 8000)
    $binary = $false
    for ($i = 0; $i -lt $head; $i++) { if ($bytes[$i] -eq 0) { $binary = $true; break } }
    if ($binary) { continue }
    $scanned++
    $lineNumber = 0
    foreach ($line in ([Text.Encoding]::UTF8.GetString($bytes) -split "`n")) {
        $lineNumber++
        foreach ($kind in $patterns.Keys) {
            $m = [regex]::Match($line, $patterns[$kind])
            if ($m.Success) {
                $findings.Add("${rel}:${lineNumber}: $kind, starting `"$($m.Value.Substring(0, 6))`"")
                break
            }
        }
    }
}

if ($findings.Count -gt 0) {
    Write-Output "scan-secrets: $($findings.Count) finding(s) in $scanned text files"
    $findings | ForEach-Object { Write-Output "  $_" }
    exit 1
}
Write-Output "scan-secrets: nothing found in $scanned text files"
exit 0

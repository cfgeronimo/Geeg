# Tests for scripts/prune-target.ps1. A stand-in for Cargo is written to the temp folder, so the
# build output of the real workspace is never touched.
# Run: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\tests\prune-target.tests.ps1
$ErrorActionPreference = 'Stop'
$prune = Join-Path (Split-Path -Parent $PSScriptRoot) 'prune-target.ps1'
$script:failed = 0
$script:ran = 0
$script:made = @()
$ascii = New-Object System.Text.ASCIIEncoding

# A stand-in for Cargo. It answers "metadata" with the given package names. It answers "clean"
# the way Cargo does: the summary goes to the error stream, not to the output. It writes the
# arguments of "clean" to clean-args.txt beside itself.
function New-FakeCargo([string[]]$Names, [int]$CleanExit) {
    $d = Join-Path ([IO.Path]::GetTempPath()) ('geeg-prune-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
    New-Item -ItemType Directory -Path $d | Out-Null
    $script:made += $d
    $packages = (@($Names) | ForEach-Object { '{"name":"' + $_ + '"}' }) -join ','
    $lines = @(
        '@echo off',
        'if "%1"=="metadata" (',
        ('  echo {"packages":[' + $packages + ']}'),
        '  exit /b 0',
        ')',
        'if "%1"=="clean" (',
        '  echo %*> "%~dp0clean-args.txt"',
        '  echo      Removed 3 files, 1.0KiB total 1>&2',
        ('  exit /b ' + $CleanExit),
        ')',
        'exit /b 9'
    )
    $path = Join-Path $d 'cargo.cmd'
    [IO.File]::WriteAllText($path, ($lines -join "`r`n") + "`r`n", $ascii)
    $path
}
function Get-CleanArguments($cargo) {
    $file = Join-Path (Split-Path -Parent $cargo) 'clean-args.txt'
    if (-not (Test-Path -LiteralPath $file)) { return $null }
    (Get-Content -LiteralPath $file -Raw).Trim()
}
# Runs the script as its own program, with both streams in one text. The streams are joined by
# cmd.exe: joined by PowerShell, a line on the error stream would end this test file.
function Invoke-Prune($cargo) {
    $out = & cmd.exe /d /c "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$prune`" -Cargo `"$cargo`" 2>&1" | Out-String
    @{ Code = $LASTEXITCODE; Out = $out }
}
function Assert($cond, $msg) { if (-not $cond) { throw $msg } }
function Test-Case($name, [scriptblock]$body) {
    $script:ran++
    try { & $body; Write-Output "ok    $name" }
    catch { $script:failed++; Write-Output "FAIL  $name :: $($_.Exception.Message)" }
}

Test-Case 'finishes when Cargo writes its summary to the error stream' {
    $cargo = New-FakeCargo @('alpha', 'beta-two') 0
    $r = Invoke-Prune $cargo
    Assert ($r.Code -eq 0) "exit code was $($r.Code): $($r.Out)"
    Assert ($r.Out -match 'Removed 3 files') "Cargo's summary is not shown: $($r.Out)"
    Assert ($r.Out -match 'Freed [\d.,-]+ GB') "the closing line is missing: $($r.Out)"
}

Test-Case 'can be called from a script that stops on errors, as check.ps1 calls it' {
    $cargo = New-FakeCargo @('alpha') 0
    $out = & $prune -Cargo $cargo | Out-String
    Assert ($out -match 'Removed 3 files') "Cargo's summary is not shown: $out"
    Assert ($out -match 'Freed [\d.,-]+ GB') "the closing line is missing: $out"
}

Test-Case 'cleans each package of the workspace by name, and nothing else' {
    $cargo = New-FakeCargo @('alpha', 'beta-two') 0
    Invoke-Prune $cargo | Out-Null
    $given = Get-CleanArguments $cargo
    Assert ($given -eq 'clean -p alpha -p beta-two') "Cargo was called with: $given"
}

Test-Case 'fails, and names the exit code, when Cargo fails' {
    $cargo = New-FakeCargo @('alpha') 3
    $r = Invoke-Prune $cargo
    Assert ($r.Code -ne 0) "exit code was 0: $($r.Out)"
    Assert ($r.Out -match 'exit code 3') "the exit code is not named: $($r.Out)"
    Assert ($r.Out -notmatch 'Freed') "it said space was freed: $($r.Out)"
}

Test-Case 'runs no clean when the workspace names no package' {
    $cargo = New-FakeCargo @() 0
    $r = Invoke-Prune $cargo
    Assert ($r.Code -ne 0) "exit code was 0: $($r.Out)"
    Assert ($null -eq (Get-CleanArguments $cargo)) "clean was run with: $(Get-CleanArguments $cargo)"
}

foreach ($d in $script:made) { Remove-Item -LiteralPath $d -Recurse -Force -ErrorAction SilentlyContinue }

Write-Output ''
Write-Output "$($script:ran) tests, $($script:ran - $script:failed) passed, $($script:failed) failed"
if ($script:failed -gt 0) { exit 1 }
exit 0

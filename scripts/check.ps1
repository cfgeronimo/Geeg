<#
.SYNOPSIS
  Runs every Phase 2 check, in order, each heavy step through scripts/heavy.ps1
  (docs/TEST_PLAN.md, section 2).

.DESCRIPTION
  Steps:
    disk     the drive has room for a build; old build output of this workspace is removed
             first when it is short
    guard    app/, docs/SPEC.md and docs/DECISIONS.md are the same as on main
    secrets  no key-shaped string and no 0.5 credential file name in the tree
    scripts  the tests of the scripts themselves
    phase1   the Phase 1 tests, compared with docs/TEST_BASELINE.md
    ui       the UI's tests, type check and build
    fmt      cargo fmt --check
    clippy   cargo clippy, warnings as errors
    rust     cargo test for the whole workspace
    tester   the tester's own tests (Python, standard library), against geeg-simhost
    bridge   the device bridge's own tests (Kotlin, on the JVM), and the bridge against the
             laptop's real listener on the loopback address
    e2e      the built app, driven by keyboard: the five steps of the first slice, then a
             stand-in phone that pairs, sends tasks and is unpaired, then an agent task.
             It opens the app's window for about two minutes, so it runs only when asked
             for: -E2e, or -Only e2e

  A step that fails stops the run. Every step is listed at the end as passed, failed or not run.

.EXAMPLE
  scripts\check.ps1
  scripts\check.ps1 -Only rust,clippy
  scripts\check.ps1 -Skip phase1
#>
[CmdletBinding()]
param(
    [string[]]$Only = @(),
    [string[]]$Skip = @(),
    [switch]$E2e
)

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Heavy = Join-Path $PSScriptRoot 'heavy.ps1'
$LogDir = Join-Path $RepoRoot '.heavy\logs'
if (-not (Test-Path -LiteralPath $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }
. (Join-Path $PSScriptRoot 'env.ps1')

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$results = New-Object System.Collections.Generic.List[object]

function Get-Tail([string]$path, [int]$lines = 30) {
    if (Test-Path -LiteralPath $path) { Get-Content -LiteralPath $path -Tail $lines | ForEach-Object { "    $_" } }
}

# Runs one command under the heavy-job lock. A resumable command (a Cargo build) that passes its
# ten-minute hold is stopped, the lock is given back, and the command is started again: Cargo
# keeps what it has compiled, so each hold stays near the ten minutes the house rule asks for.
function Invoke-HeavyStep {
    param([string]$What, [string]$Command, [string]$WorkDir = $RepoRoot, [int]$Minutes = 10,
        [switch]$Gradle, [int]$Resumes = 0, [string]$LogName)
    $log = Join-Path $LogDir "$stamp-$LogName.log"
    for ($try = 0; $try -le $Resumes; $try++) {
        $heavyArgs = @{ What = "check: $What"; Command = $Command; WorkDir = $WorkDir; TimeoutMinutes = $Minutes; Log = $log }
        if ($Gradle) { $heavyArgs.Gradle = $true }
        & $Heavy @heavyArgs | ForEach-Object { Write-Host "  $_" }
        $code = $LASTEXITCODE
        if ($code -ne 124 -or $try -eq $Resumes) { break }
        Write-Host "  the hold ran out; giving the lock a rest, then going on"
        Start-Sleep -Seconds 20
    }
    return @{ Code = $code; Log = $log }
}

# The drive must have room before anything is built. On 2026-12-18 old build output of this
# workspace filled drive C: and stopped a build; a full system drive puts the whole laptop at
# risk. When room is short, the old output of the workspace's own crates is removed first.
function Step-Disk {
    $drive = Get-PSDrive -Name ((Get-Item -LiteralPath $RepoRoot).PSDrive.Name)
    $free = [math]::Round($drive.Free / 1GB, 1)
    if ($free -lt 8) {
        Write-Host "  $($drive.Name): has $free GB free. Removing old build output of this workspace's own crates."
        & (Join-Path $PSScriptRoot 'prune-target.ps1') | ForEach-Object { Write-Host "  $_" }
        $free = [math]::Round((Get-PSDrive -Name $drive.Name).Free / 1GB, 1)
    }
    Write-Host "  $($drive.Name): has $free GB free"
    if ($free -lt 4) { return "$($drive.Name): has only $free GB free, and a full check needs about 4 GB. Free some space first." }
    return $null
}

function Step-Guard {
    $changed = & cmd.exe /d /c "git -C `"$RepoRoot`" diff --name-only main -- app docs/SPEC.md docs/DECISIONS.md 2>&1"
    if ($LASTEXITCODE -ne 0) { return "git diff failed: $changed" }
    $untracked = & cmd.exe /d /c "git -C `"$RepoRoot`" ls-files --others --exclude-standard -- app 2>&1"
    $all = @($changed) + @($untracked) | Where-Object { $_ }
    if ($all.Count -gt 0) { return "these differ from main: $($all -join ', ')" }
    return $null
}

function Step-Secrets {
    $out = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'scan-secrets.ps1') -Root $RepoRoot
    $code = $LASTEXITCODE
    $out | ForEach-Object { Write-Host "  $_" }
    if ($code -ne 0) { return 'the secret scan found something' }
    return $null
}

function Step-Scripts {
    foreach ($t in (Get-ChildItem (Join-Path $PSScriptRoot 'tests') -Filter '*.tests.ps1' | Sort-Object Name)) {
        $out = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $t.FullName
        $code = $LASTEXITCODE
        Write-Host "  $($t.Name): $($out | Select-Object -Last 1)"
        if ($code -ne 0) {
            $out | Where-Object { $_ -match '^FAIL' } | ForEach-Object { Write-Host "    $_" }
            return "$($t.Name) failed"
        }
    }
    return $null
}

function Get-BaselineNumber([string]$label) {
    $doc = Get-Content -LiteralPath (Join-Path $RepoRoot 'docs\TEST_BASELINE.md')
    foreach ($line in $doc) {
        if ($line -match ('^\|\s*' + [regex]::Escape($label) + '\s*\|\s*(\d+)\s*\|')) { return [int]$Matches[1] }
    }
    throw "docs/TEST_BASELINE.md has no row '$label'"
}

function Step-Phase1 {
    # --rerun: the tests are run, not taken from an earlier run that Gradle finds up to date.
    $cmd = '.\gradlew.bat testDebugUnitTest --rerun --console=plain --max-workers=2 "-Dorg.gradle.jvmargs=-Xmx2g -Dfile.encoding=UTF-8" -Pkotlin.compiler.execution.strategy=in-process'
    $r = Invoke-HeavyStep -What 'phase 1 tests' -Command $cmd -Gradle -Minutes 12 -LogName 'phase1'
    if ($r.Code -ne 0) { Get-Tail $r.Log | Write-Host; return "gradlew exited with $($r.Code)" }
    $tests = 0; $failed = 0; $errors = 0; $skipped = 0
    $xmlFiles = @(Get-ChildItem (Join-Path $RepoRoot 'app\build\test-results\testDebugUnitTest') -Filter '*.xml' -ErrorAction SilentlyContinue)
    foreach ($f in $xmlFiles) {
        $suite = ([xml](Get-Content -LiteralPath $f.FullName -Raw)).testsuite
        $tests += [int]$suite.tests; $failed += [int]$suite.failures; $errors += [int]$suite.errors; $skipped += [int]$suite.skipped
    }
    $wantTests = Get-BaselineNumber 'Tests run'
    $wantSkipped = Get-BaselineNumber 'Skipped'
    Write-Host "  phase 1: $tests run, $failed failed, $errors errors, $skipped skipped (baseline: $wantTests run, 0 failed, $wantSkipped skipped)"
    if ($failed -ne 0 -or $errors -ne 0) { return "$failed failed, $errors errors" }
    if ($tests -ne $wantTests -or $skipped -ne $wantSkipped) { return "the counts differ from docs/TEST_BASELINE.md" }
    return $null
}

function Step-Ui {
    $ui = Join-Path $RepoRoot 'laptop'
    if (-not (Test-Path -LiteralPath (Join-Path $ui 'node_modules'))) {
        return 'laptop\node_modules is missing. Run: npm ci --ignore-scripts (in laptop\)'
    }
    $r = Invoke-HeavyStep -What 'ui tests' -Command 'npm test' -WorkDir $ui -Minutes 10 -LogName 'ui-test'
    if ($r.Code -ne 0) { Get-Tail $r.Log 60 | Write-Host; return "npm test exited with $($r.Code)" }
    Get-Content -LiteralPath $r.Log | Where-Object { $_ -match 'Test Files|Tests ' } | ForEach-Object { Write-Host "  $($_.Trim())" }
    $r = Invoke-HeavyStep -What 'ui build' -Command 'npm run build' -WorkDir $ui -Minutes 10 -LogName 'ui-build'
    if ($r.Code -ne 0) { Get-Tail $r.Log 60 | Write-Host; return "npm run build exited with $($r.Code)" }
    return $null
}

function Step-Fmt {
    $out = & cmd.exe /d /c "cd /d `"$RepoRoot`" && cargo fmt --all --check 2>&1"
    if ($LASTEXITCODE -ne 0) { $out | Select-Object -First 40 | ForEach-Object { Write-Host "    $_" }; return 'cargo fmt --check found differences' }
    return $null
}

function Step-Clippy {
    $r = Invoke-HeavyStep -What 'clippy' -Command 'cargo clippy --workspace --all-targets --locked -- -D warnings' -Minutes 10 -Resumes 4 -LogName 'clippy'
    if ($r.Code -ne 0) { Get-Tail $r.Log 60 | Write-Host; return "cargo clippy exited with $($r.Code)" }
    return $null
}

function Step-Rust {
    $r = Invoke-HeavyStep -What 'rust build for tests' -Command 'cargo test --workspace --locked --no-run' -Minutes 10 -Resumes 6 -LogName 'rust-build'
    if ($r.Code -ne 0) { Get-Tail $r.Log 60 | Write-Host; return "cargo test --no-run exited with $($r.Code)" }
    $r = Invoke-HeavyStep -What 'rust tests' -Command 'cargo test --workspace --locked' -Minutes 10 -LogName 'rust-test'
    $passed = 0; $failedTests = 0; $ignored = 0
    if (Test-Path -LiteralPath $r.Log) {
        foreach ($line in (Get-Content -LiteralPath $r.Log)) {
            if ($line -match '^test result: \w+\. (\d+) passed; (\d+) failed; (\d+) ignored') {
                $passed += [int]$Matches[1]; $failedTests += [int]$Matches[2]; $ignored += [int]$Matches[3]
            }
        }
    }
    Write-Host "  rust: $passed passed, $failedTests failed, $ignored ignored"
    if ($r.Code -ne 0) { Get-Tail $r.Log 80 | Write-Host; return "cargo test exited with $($r.Code)" }
    return $null
}

# The device bridge: its own tests on the JVM, and then the bridge itself against the laptop's
# real listener over TLS on the loopback address (docs/TEST_PLAN.md, section 5, Gate 3). The
# laptop is geeg-listener-probe: the real core and listener in a throwaway folder.
function Step-Bridge {
    $r = Invoke-HeavyStep -What 'listener probe build' -Command 'cargo build -p geeg-transport --bin geeg-listener-probe --locked' -Minutes 10 -Resumes 4 -LogName 'probe-build'
    if ($r.Code -ne 0) { Get-Tail $r.Log 40 | Write-Host; return "cargo build exited with $($r.Code)" }
    $probe = Join-Path $RepoRoot 'target\debug\geeg-listener-probe.exe'
    $cmd = '.\gradlew.bat :mobile:devicebridge:test --rerun --console=plain --max-workers=2 "-Dorg.gradle.jvmargs=-Xmx2g -Dfile.encoding=UTF-8" -Pkotlin.compiler.execution.strategy=in-process "-Pgeeg.probe=' + $probe + '"'
    $r = Invoke-HeavyStep -What 'bridge tests' -Command $cmd -Gradle -Minutes 12 -LogName 'bridge'
    $tests = 0; $failed = 0; $errors = 0; $skipped = 0; $endToEnd = 0
    $xmlFiles = @(Get-ChildItem (Join-Path $RepoRoot 'mobile\devicebridge\build\test-results\test') -Filter '*.xml' -ErrorAction SilentlyContinue)
    foreach ($f in $xmlFiles) {
        $suite = ([xml](Get-Content -LiteralPath $f.FullName -Raw)).testsuite
        $tests += [int]$suite.tests; $failed += [int]$suite.failures; $errors += [int]$suite.errors; $skipped += [int]$suite.skipped
        if ($suite.name -like '*LaptopEndToEndTest') { $endToEnd = [int]$suite.tests - [int]$suite.skipped }
    }
    Write-Host "  bridge: $tests run, $failed failed, $errors errors, $skipped skipped; end to end against the listener: $endToEnd"
    if ($r.Code -ne 0) { Get-Tail $r.Log 60 | Write-Host; return "gradlew exited with $($r.Code)" }
    if ($failed -ne 0 -or $errors -ne 0) { return "$failed failed, $errors errors" }
    # A test that was skipped proves nothing, and the end-to-end test skips itself without a laptop.
    if ($skipped -ne 0 -or $endToEnd -lt 1) { return "the end-to-end test against the listener did not run" }
    return $null
}

# The tester's own tests (Gate 6): Python's standard library, against the simulation host that the
# rust step built. A test that needs it and does not find it fails here instead of skipping.
function Step-Tester {
    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if (-not $launcher) { return 'py.exe, the Python launcher, was not found' }
    $simhost = Join-Path $RepoRoot 'target\debug\geeg-simhost.exe'
    if (-not (Test-Path -LiteralPath $simhost)) { return 'geeg-simhost.exe is missing: the rust step builds it' }
    $env:GEEG_TESTER_REQUIRE_SIMHOST = '1'
    $r = Invoke-HeavyStep -What 'tester tests' -Command 'py -3.12 -E -s -m unittest discover -s tester/tests -t tester' -Minutes 10 -LogName 'tester'
    Remove-Item Env:\GEEG_TESTER_REQUIRE_SIMHOST -ErrorAction SilentlyContinue
    $ran = Get-Content -LiteralPath $r.Log | Where-Object { $_ -match '^Ran \d+ tests' } | Select-Object -Last 1
    $verdict = Get-Content -LiteralPath $r.Log | Where-Object { $_ -match '^(OK|FAILED)' } | Select-Object -Last 1
    Write-Host "  tester: $ran; $verdict"
    if ($r.Code -ne 0) { Get-Tail $r.Log 60 | Write-Host; return "the tester's tests exited with $($r.Code)" }
    if ($verdict -match 'skipped') { return 'a tester test was skipped' }
    return $null
}

# The app itself, by keyboard. Each run uses a throwaway data folder and holds the listener for
# phones on the loopback address.
#   slice.mjs   the five steps of the first slice (Gate 2)
#   bridge.mjs  a stand-in for the N30's bridge pairs, sends tasks and is unpaired (Gate 3)
#   agents.mjs  an agent task with the fake model, approved once from the Approvals page (Gate 5)
function Step-E2e {
    $r = Invoke-HeavyStep -What 'app build' -Command 'cargo build -p geeg-harness --locked' -Minutes 10 -Resumes 4 -LogName 'app-build'
    if ($r.Code -ne 0) { Get-Tail $r.Log 40 | Write-Host; return "cargo build exited with $($r.Code)" }
    $exe = Join-Path $RepoRoot 'target\debug\geeg-harness.exe'
    foreach ($run in @(@{ Script = 'slice.mjs'; Out = '.heavy\e2e' }, @{ Script = 'bridge.mjs'; Out = '.heavy\e2e-bridge' }, @{ Script = 'agents.mjs'; Out = '.heavy\e2e-agents' })) {
        $out = Join-Path $RepoRoot $run.Out
        $log = Join-Path $LogDir "$stamp-e2e-$([IO.Path]::GetFileNameWithoutExtension($run.Script)).log"
        Write-Host "  $($run.Script)"
        & cmd.exe /d /c "node `"$(Join-Path $PSScriptRoot "e2e\$($run.Script)")`" `"$exe`" `"$out`" > `"$log`" 2>&1"
        $code = $LASTEXITCODE
        Get-Content -LiteralPath $log | Where-Object { $_ -match '^\[e2e' } | ForEach-Object { Write-Host "  $_" }
        if ($code -ne 0) { Get-Tail $log 30 | Write-Host; return "the end-to-end run $($run.Script) exited with $code" }
    }
    return $null
}

$steps = [ordered]@{
    disk    = ${function:Step-Disk}
    guard   = ${function:Step-Guard}
    secrets = ${function:Step-Secrets}
    scripts = ${function:Step-Scripts}
    phase1  = ${function:Step-Phase1}
    ui      = ${function:Step-Ui}
    fmt     = ${function:Step-Fmt}
    clippy  = ${function:Step-Clippy}
    rust    = ${function:Step-Rust}
    tester  = ${function:Step-Tester}
    bridge  = ${function:Step-Bridge}
    e2e     = ${function:Step-E2e}
}

foreach ($name in @($Only) + @($Skip)) {
    if ($name -and -not $steps.Contains($name)) { throw "unknown step '$name'. Steps: $($steps.Keys -join ', ')" }
}

$stopped = $false
foreach ($name in $steps.Keys) {
    if (($Only.Count -gt 0 -and $Only -notcontains $name) -or ($Skip -contains $name)) {
        $results.Add([pscustomobject]@{ Step = $name; Result = 'not run'; Seconds = ''; Note = 'left out on the command line' })
        continue
    }
    if ($name -eq 'e2e' -and -not $E2e -and $Only -notcontains 'e2e') {
        $results.Add([pscustomobject]@{ Step = $name; Result = 'not run'; Seconds = ''; Note = 'opens the app window; ask for it with -E2e' })
        continue
    }
    if ($stopped) {
        $results.Add([pscustomobject]@{ Step = $name; Result = 'not run'; Seconds = ''; Note = 'an earlier step failed' })
        continue
    }
    Write-Host "== $name"
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $problem = $null
    try { $problem = & $steps[$name] } catch { $problem = $_.Exception.Message }
    $seconds = [math]::Round($watch.Elapsed.TotalSeconds, 1)
    if ($problem) {
        $results.Add([pscustomobject]@{ Step = $name; Result = 'FAILED'; Seconds = $seconds; Note = "$problem" })
        $stopped = $true
    }
    else {
        $results.Add([pscustomobject]@{ Step = $name; Result = 'passed'; Seconds = $seconds; Note = '' })
    }
}

Write-Host ''
$commit = (& cmd.exe /d /c "git -C `"$RepoRoot`" rev-parse --short HEAD 2>nul")
Write-Host "check.ps1 at commit $commit"
($results | Format-Table -AutoSize | Out-String).TrimEnd() | Write-Host
if ($results | Where-Object { $_.Result -eq 'FAILED' }) { exit 1 }
exit 0

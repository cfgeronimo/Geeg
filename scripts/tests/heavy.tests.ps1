# Tests for scripts/heavy.ps1.
# Every case points the lock at a temp folder through GEEG_HEAVY_LOCK. C:\Geeg is never touched.
# Run: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\tests\heavy.tests.ps1
$ErrorActionPreference = 'Stop'
$heavy = Join-Path (Split-Path -Parent $PSScriptRoot) 'heavy.ps1'
$script:failed = 0
$script:ran = 0
# These tests point the wrapper at a sandbox. The variables are put back at the end, so a session
# that ran the tests cannot go on to skip the real lock.
$savedLock = $env:GEEG_HEAVY_LOCK
$savedJournal = $env:GEEG_HEAVY_JOURNAL
$utf8 = New-Object System.Text.UTF8Encoding($false)
$me = 'phase2 harness'

function Get-Now { [double]([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()) / 1000 }
function Get-MyStart { [double](([DateTimeOffset](Get-Process -Id $PID).StartTime).ToUnixTimeMilliseconds()) / 1000 }
function New-Sandbox {
    $d = Join-Path ([IO.Path]::GetTempPath()) ('geeg-heavy-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
    New-Item -ItemType Directory -Path $d | Out-Null
    $d
}
function Write-Json($path, $obj) { [IO.File]::WriteAllText($path, ($obj | ConvertTo-Json -Compress), $utf8) }
function Read-Json($path) { [IO.File]::ReadAllText($path) | ConvertFrom-Json }
function Get-HeavyArgs($dir, [string[]]$more) {
    $base = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $heavy, '-WorkDir', $dir,
        '-PollSeconds', '1', '-Log', (Join-Path $dir 'job.log'))
    if ($more -notcontains '-MinFreeGB') { $base += @('-MinFreeGB', '0') }
    $base + $more
}
function Set-HeavyEnv($dir) {
    $env:GEEG_HEAVY_LOCK = Join-Path $dir 'heavy.lock'
    $env:GEEG_HEAVY_JOURNAL = Join-Path $dir 'journal.jsonl'
}
function Invoke-Heavy($dir, [string[]]$more) {
    Set-HeavyEnv $dir
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $a = Get-HeavyArgs $dir $more
    $out = & powershell.exe @a | Out-String
    @{ Code = $LASTEXITCODE; Out = $out; Seconds = $sw.Elapsed.TotalSeconds }
}
function Start-Heavy($dir, [string[]]$more) {
    Set-HeavyEnv $dir
    $line = (Get-HeavyArgs $dir $more | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }) -join ' '
    $p = Start-Process powershell.exe -ArgumentList $line -PassThru -WindowStyle Hidden
    $null = $p.Handle
    $p
}
function Get-DeadPid {
    $p = Start-Process cmd.exe -ArgumentList '/c exit 0' -PassThru -WindowStyle Hidden
    $p.WaitForExit()
    $p.Id
}
function Assert($cond, $msg) { if (-not $cond) { throw $msg } }
function Test-Case($name, [scriptblock]$body) {
    $script:ran++
    try { & $body; Write-Output "ok    $name" }
    catch { $script:failed++; Write-Output "FAIL  $name :: $($_.Exception.Message)" }
}
function Touch($dir) { "copy /y nul $dir\ran.txt" }

Test-Case 'runs the job and returns exit code 0' {
    $d = New-Sandbox
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d))
    Assert ($r.Code -eq 0) "exit code was $($r.Code): $($r.Out)"
    Assert (Test-Path "$d\ran.txt") 'the job did not run'
}

Test-Case 'removes the lock after a job that succeeds' {
    $d = New-Sandbox
    $null = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d))
    Assert (-not (Test-Path "$d\heavy.lock")) 'the lock was left behind'
}

Test-Case 'returns the exit code of a job that fails' {
    $d = New-Sandbox
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', 'cmd /c exit 3')
    Assert ($r.Code -eq 3) "exit code was $($r.Code)"
}

Test-Case 'removes the lock after a job that fails' {
    $d = New-Sandbox
    $null = Invoke-Heavy $d @('-What', 'unit test', '-Command', 'cmd /c exit 3')
    Assert (-not (Test-Path "$d\heavy.lock")) 'the lock was left behind'
}

Test-Case 'holds a lock in the 0.5 format while the job runs' {
    $d = New-Sandbox
    $t0 = Get-Now
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', "copy /y $d\heavy.lock $d\seen.json")
    Assert ($r.Code -eq 0) "exit code was $($r.Code): $($r.Out)"
    $bytes = [IO.File]::ReadAllBytes("$d\seen.json")
    Assert ($bytes[0] -eq 0x7B) 'the lock starts with a byte-order mark, which the 0.5 tools cannot read'
    $j = Read-Json "$d\seen.json"
    Assert ($j.who -eq $me) "who was '$($j.who)'"
    Assert ($j.what -eq 'unit test') "what was '$($j.what)'"
    Assert (($j.at -ge [math]::Floor($t0)) -and ($j.at -le (Get-Now) + 1)) "at was $($j.at)"
    Assert ($j.pid -gt 0) "pid was '$($j.pid)'"
    Assert ($j.started -gt 0 -and $j.started -le $j.at + 1) "started was '$($j.started)'"
}

Test-Case 'waits for a live lock, marks itself as waiting, and gives up with 125' {
    $d = New-Sandbox
    $theirs = @{ who = 'other'; what = 'x'; at = [int](Get-Now); pid = $PID; started = (Get-MyStart) }
    Write-Json "$d\heavy.lock" $theirs
    $p = Start-Heavy $d @('-What', 'unit test', '-Command', (Touch $d), '-MaxWaitSeconds', '6')
    $sawWait = $false
    for ($i = 0; $i -lt 60 -and -not $p.HasExited; $i++) {
        if (Test-Path "$d\heavy.wait") { try { if ((Read-Json "$d\heavy.wait").who -eq $me) { $sawWait = $true; break } } catch {} }
        Start-Sleep -Milliseconds 200
    }
    $p.WaitForExit()
    Assert $sawWait 'heavy.wait was never written'
    Assert ($p.ExitCode -eq 125) "exit code was $($p.ExitCode)"
    Assert (-not (Test-Path "$d\ran.txt")) 'the job ran while the lock was held'
    Assert ((Read-Json "$d\heavy.lock").who -eq 'other') 'the other holder''s lock was changed'
    Assert (-not (Test-Path "$d\heavy.wait")) 'its own wait marker was left behind'
}

Test-Case 'treats a fresh lock without a pid as held' {
    $d = New-Sandbox
    Write-Json "$d\heavy.lock" @{ who = 'other'; what = 'x'; at = [int](Get-Now) }
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d), '-MaxWaitSeconds', '2')
    Assert ($r.Code -eq 125) "exit code was $($r.Code)"
    Assert (-not (Test-Path "$d\ran.txt")) 'the job ran while the lock was held'
}

Test-Case 'treats a lock it cannot parse as held, by the file time' {
    $d = New-Sandbox
    [IO.File]::WriteAllText("$d\heavy.lock", 'not json', $utf8)
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d), '-MaxWaitSeconds', '2')
    Assert ($r.Code -eq 125) "exit code was $($r.Code)"
}

Test-Case 'takes over a lock older than 45 minutes' {
    $d = New-Sandbox
    Write-Json "$d\heavy.lock" @{ who = 'other'; what = 'x'; at = [int](Get-Now) - 46 * 60; pid = $PID; started = (Get-MyStart) }
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d), '-MaxWaitSeconds', '2')
    Assert ($r.Code -eq 0) "exit code was $($r.Code): $($r.Out)"
    Assert (Test-Path "$d\ran.txt") 'the job did not run'
}

Test-Case 'takes over at once when the holder''s process is gone' {
    $d = New-Sandbox
    Write-Json "$d\heavy.lock" @{ who = 'other'; what = 'x'; at = [int](Get-Now); pid = (Get-DeadPid); started = (Get-Now) }
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d), '-MaxWaitSeconds', '2')
    Assert ($r.Code -eq 0) "exit code was $($r.Code): $($r.Out)"
}

Test-Case 'takes over when the pid now belongs to a process started at another time' {
    $d = New-Sandbox
    Write-Json "$d\heavy.lock" @{ who = 'other'; what = 'x'; at = [int](Get-Now); pid = $PID; started = (Get-MyStart) - 1000 }
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d), '-MaxWaitSeconds', '2')
    Assert ($r.Code -eq 0) "exit code was $($r.Code): $($r.Out)"
}

Test-Case 'leaves another job''s fresh wait marker alone and lets it go first' {
    $d = New-Sandbox
    Write-Json "$d\heavy.wait" @{ who = 'other'; what = 'x'; at = [int](Get-Now) }
    $before = [IO.File]::ReadAllText("$d\heavy.wait")
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d), '-MaxWaitSeconds', '2')
    Assert ($r.Code -eq 125) "exit code was $($r.Code)"
    Assert ([IO.File]::ReadAllText("$d\heavy.wait") -eq $before) 'the other job''s wait marker was changed'
}

Test-Case 'ignores a wait marker older than 15 minutes' {
    $d = New-Sandbox
    Write-Json "$d\heavy.wait" @{ who = 'other'; what = 'x'; at = [int](Get-Now) - 16 * 60 }
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d), '-MaxWaitSeconds', '2')
    Assert ($r.Code -eq 0) "exit code was $($r.Code): $($r.Out)"
}

Test-Case 'waits for l1.writing up to the limit and never deletes it' {
    $d = New-Sandbox
    [IO.File]::WriteAllText("$d\l1.writing", '', $utf8)
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d), '-L1WaitSeconds', '3')
    Assert ($r.Code -eq 0) "exit code was $($r.Code): $($r.Out)"
    Assert ($r.Seconds -ge 3) "it waited only $($r.Seconds) s"
    Assert (Test-Path "$d\l1.writing") 'l1.writing was deleted'
    Assert ($r.Out -match 'l1\.writing') 'the wait was not reported'
}

Test-Case 'reports an l1.writing older than 10 minutes as stale and goes on' {
    $d = New-Sandbox
    [IO.File]::WriteAllText("$d\l1.writing", '', $utf8)
    (Get-Item "$d\l1.writing").LastWriteTimeUtc = [DateTime]::UtcNow.AddMinutes(-11)
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d), '-L1WaitSeconds', '30')
    Assert ($r.Code -eq 0) "exit code was $($r.Code): $($r.Out)"
    Assert ($r.Out -match 'stale') 'the stale marker was not reported'
    Assert ($r.Seconds -lt 25) "it waited $($r.Seconds) s for a stale marker"
    Assert (Test-Path "$d\l1.writing") 'l1.writing was deleted'
}

Test-Case 'stops a job that runs past its time limit, with exit code 124' {
    $d = New-Sandbox
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', 'ping -n 60 127.0.0.1', '-TimeoutSeconds', '3')
    Assert ($r.Code -eq 124) "exit code was $($r.Code): $($r.Out)"
    Assert ($r.Seconds -lt 30) "it took $($r.Seconds) s"
    Assert (-not (Test-Path "$d\heavy.lock")) 'the lock was left behind'
}

Test-Case 'refuses to start when free memory is under the minimum, with exit code 126' {
    $d = New-Sandbox
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d), '-MinFreeGB', '99999', '-MemWaitSeconds', '1')
    Assert ($r.Code -eq 126) "exit code was $($r.Code): $($r.Out)"
    Assert (-not (Test-Path "$d\ran.txt")) 'the job ran'
    Assert (-not (Test-Path "$d\heavy.lock")) 'a lock was left behind'
}

Test-Case 'stops the Gradle daemon after a Gradle job that fails' {
    $d = New-Sandbox
    [IO.File]::WriteAllText("$d\gradlew.bat", "@echo off`r`nif `"%1`"==`"--stop`" echo stopped> `"%~dp0stopped.txt`"`r`n", $utf8)
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', 'cmd /c exit 5', '-Gradle')
    Assert ($r.Code -eq 5) "exit code was $($r.Code): $($r.Out)"
    Assert (Test-Path "$d\stopped.txt") 'gradlew --stop was not run'
}

Test-Case 'refreshes the lock time during a long hold' {
    $d = New-Sandbox
    $cmd = "copy /y $d\heavy.lock $d\first.json & ping -n 7 127.0.0.1 & copy /y $d\heavy.lock $d\second.json"
    $r = Invoke-Heavy $d @('-What', 'unit test', '-Command', $cmd, '-BeatSeconds', '1')
    Assert ($r.Code -eq 0) "exit code was $($r.Code): $($r.Out)"
    $a = (Read-Json "$d\first.json").at
    $b = (Read-Json "$d\second.json").at
    Assert ($b - $a -ge 3) "at moved from $a to $b"
}

Test-Case 'writes the job''s output to the log file' {
    $d = New-Sandbox
    $null = Invoke-Heavy $d @('-What', 'unit test', '-Command', 'cmd /c echo marker-7731')
    Assert ((Get-Content "$d\job.log" -Raw) -match 'marker-7731') 'the output is not in the log'
}

Test-Case 'journals the start and the end of a job' {
    $d = New-Sandbox
    $null = Invoke-Heavy $d @('-What', 'unit test', '-Command', 'cmd /c exit 4')
    $lines = @(Get-Content "$d\journal.jsonl" | ForEach-Object { $_ | ConvertFrom-Json })
    Assert ($lines.Count -eq 2) "journal has $($lines.Count) lines"
    Assert ($lines[0].event -eq 'start' -and $lines[0].what -eq 'unit test') 'no start line'
    Assert ($lines[1].event -eq 'end' -and $lines[1].exit -eq 4 -and $lines[1].id -eq $lines[0].id) 'no matching end line'
}

Test-Case 'reports an earlier job that never finished, once' {
    $d = New-Sandbox
    $start = @{ event = 'start'; id = 'abc'; what = 'earlier build'; at = [int](Get-Now) - 600; pid = (Get-DeadPid); started = 1.0 }
    [IO.File]::WriteAllText("$d\journal.jsonl", (($start | ConvertTo-Json -Compress) + "`n"), $utf8)
    $r1 = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d))
    Assert ($r1.Out -match 'did not finish' -and $r1.Out -match 'earlier build') "not reported: $($r1.Out)"
    $r2 = Invoke-Heavy $d @('-What', 'unit test', '-Command', (Touch $d))
    Assert ($r2.Out -notmatch 'did not finish') 'reported a second time'
}

function Get-Marked($guid) {
    @(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "*$guid*" -and $_.CommandLine -notlike '*heavy.ps1*' })
}

Test-Case 'stops the job when the wrapper itself is killed' {
    $d = New-Sandbox
    $guid = [guid]::NewGuid().ToString('N')
    $p = Start-Heavy $d @('-What', 'unit test', '-Command', "powershell -NoProfile -Command Start-Sleep -Seconds 120; echo $guid")
    try {
        for ($i = 0; $i -lt 200 -and (Get-Marked $guid).Count -eq 0; $i++) { Start-Sleep -Milliseconds 200 }
        Assert ((Get-Marked $guid).Count -gt 0) 'the job never started'
        Stop-Process -Id $p.Id -Force
        for ($i = 0; $i -lt 50 -and (Get-Marked $guid).Count -gt 0; $i++) { Start-Sleep -Milliseconds 200 }
        Assert ((Get-Marked $guid).Count -eq 0) 'the job went on running after its wrapper was killed: a build with no lock'
    }
    finally { Get-Marked $guid | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } }
}

Test-Case 'does not delete a lock that another job took while it was deciding' {
    $d = New-Sandbox
    Write-Json "$d\heavy.lock" @{ who = 'gone'; what = 'x'; at = [int](Get-Now) - 46 * 60 }
    $p = Start-Heavy $d @('-What', 'unit test', '-Command', (Touch $d), '-TakePauseMilliseconds', '3000', '-MaxWaitSeconds', '6')
    Start-Sleep -Milliseconds 1500
    Write-Json "$d\heavy.lock" @{ who = 'other'; what = 'y'; at = [int](Get-Now); pid = $PID; started = (Get-MyStart) }
    $p.WaitForExit()
    Assert ($p.ExitCode -eq 125) "exit code was $($p.ExitCode)"
    Assert (-not (Test-Path "$d\ran.txt")) 'the job ran beside the other job'
    Assert ((Read-Json "$d\heavy.lock").who -eq 'other') 'the other job''s fresh lock was deleted'
}

Test-Case 'the 0.5 tool reads the lock as held by this wrapper' {
    $tool = 'C:\Geeg-github-v05\laptop\swarm\heavy.py'
    if (-not (Test-Path $tool) -or -not (Get-Command py -ErrorAction SilentlyContinue)) {
        Write-Output '      (skipped: the 0.5 checkout or Python is not here)'
        return
    }
    $d = New-Sandbox
    $r = Invoke-Heavy $d @('-What', 'interop check', '-Command', "py -I $tool holder")
    Assert ($r.Code -eq 0) "heavy.py holder exited with $($r.Code): it saw no live holder. $($r.Out)"
    $holder = (Get-Content "$d\job.log" | Where-Object { $_ -match '^\{' } | Select-Object -First 1) | ConvertFrom-Json
    Assert ($holder.who -eq $me -and $holder.what -eq 'interop check') "holder was $($holder.who): $($holder.what)"
}

Write-Output ''
Write-Output "$($script:ran) tests, $($script:ran - $script:failed) passed, $($script:failed) failed"
$env:GEEG_HEAVY_LOCK = $savedLock
$env:GEEG_HEAVY_JOURNAL = $savedJournal
if ($script:failed -gt 0) { exit 1 }
exit 0

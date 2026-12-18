<#
.SYNOPSIS
  Runs one heavy job (a build or a test run) under this laptop's heavy-job rule.

.DESCRIPTION
  The laptop also runs the 0.5 system. Its house rule is one heavy job at a time, taken in turn
  through the lock file C:\Geeg\heavy.lock (docs/TEST_PLAN.md, section 3). This script follows the
  procedure in the 0.5 line's AGENTS.md and the lock format of its heavy.py and heavylock.py:

    1. Wait while another job holds a live lock: under 45 minutes old, and its holder not gone.
       While waiting, write the wait marker heavy.wait.
    2. Wait up to 60 seconds for l1.writing to go away. Older than 10 minutes is reported as
       stale. It is never deleted.
    3. Write the lock {"who","what","at","pid","started"} and run one job.
    4. Stop the Gradle daemon after a Gradle job, also when the job fails.
    5. Delete the lock, also when the job fails.

  It writes heavy.lock and heavy.wait in C:\Geeg and nothing else there.

  The job runs hidden, at below-normal priority, with its output in a log file. A job that passes
  its time limit is stopped.

  Exit codes: the job's own code; 124 the job passed its time limit; 125 the lock did not come
  free in time; 126 too little free memory to start.

.EXAMPLE
  scripts\heavy.ps1 -What 'phase 1 tests' -Command 'gradlew.bat testDebugUnitTest' -Gradle
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$What,
    [Parameter(Mandatory = $true)][string]$Command,
    [string]$WorkDir = '',
    [string]$Log = '',
    [int]$TimeoutMinutes = 10,
    [int]$MaxWaitMinutes = 60,
    [double]$MinFreeGB = 2.0,
    [switch]$Gradle,
    [string]$Who = 'phase2 harness',
    # Finer limits, in seconds. Zero means "use the minutes above". Used by the tests.
    [int]$TimeoutSeconds = 0,
    [int]$MaxWaitSeconds = 0,
    [int]$PollSeconds = 20,
    [int]$L1WaitSeconds = 60,
    [int]$MemWaitSeconds = 300,
    [int]$BeatSeconds = 240
)

$ErrorActionPreference = 'Stop'

$RepoRoot = Split-Path -Parent $PSScriptRoot
if (-not $WorkDir) { $WorkDir = $RepoRoot }
$LockPath = if ($env:GEEG_HEAVY_LOCK) { $env:GEEG_HEAVY_LOCK } else { 'C:\Geeg\heavy.lock' }
$WaitPath = [IO.Path]::ChangeExtension($LockPath, '.wait')
$L1Path = Join-Path (Split-Path -Parent $LockPath) 'l1.writing'
$JournalPath = if ($env:GEEG_HEAVY_JOURNAL) { $env:GEEG_HEAVY_JOURNAL } else { Join-Path $RepoRoot '.heavy\journal.jsonl' }

# The same limits as the 0.5 line's heavy.py.
$StaleSeconds = 45 * 60
$WaitStaleSeconds = 15 * 60
$L1StaleSeconds = 10 * 60
$BootSlackSeconds = 10
$StartSlackSeconds = 5

if ($TimeoutSeconds -le 0) { $TimeoutSeconds = $TimeoutMinutes * 60 }
if ($MaxWaitSeconds -le 0) { $MaxWaitSeconds = $MaxWaitMinutes * 60 }

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
Add-Type -Namespace Geeg -Name Tick -MemberDefinition '[DllImport("kernel32.dll")] public static extern ulong GetTickCount64();'

function Say([string]$text) { Write-Output ("[heavy {0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $text) }
function Get-Now { [double]([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()) / 1000 }
function Get-BootTime { (Get-Now) - ([double][Geeg.Tick]::GetTickCount64() / 1000) }
function ConvertTo-Epoch([DateTime]$t) { [double](([DateTimeOffset]$t).ToUnixTimeMilliseconds()) / 1000 }

# -> 'gone' when there is no such process, a start time in epoch seconds, or $null when the
# process exists but its start time cannot be read. Unknown counts as alive.
function Get-ProcessStart([int]$id) {
    try { $p = Get-Process -Id $id -ErrorAction Stop } catch { return 'gone' }
    try {
        if ($p.HasExited) { return 'gone' }
        return (ConvertTo-Epoch $p.StartTime)
    }
    catch { return $null }
}

# -> $null when there is no file, else @{ Data; At }. A file that cannot be parsed counts by its
# file time, as in heavy.py.
function Read-Marker([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return $null }
    $data = $null
    $at = $null
    try {
        $parsed = [IO.File]::ReadAllText($path) | ConvertFrom-Json
        if ($parsed -is [pscustomobject]) { $data = $parsed }
    }
    catch { $data = $null }
    if ($data -and $null -ne $data.at) { try { $at = [double]$data.at } catch { $at = $null } }
    if ($null -eq $at) {
        try { $at = ConvertTo-Epoch (Get-Item -LiteralPath $path).LastWriteTimeUtc } catch { return $null }
    }
    @{ Data = $data; At = $at }
}

function Get-DeadReason($data, [double]$at) {
    if ($at -lt ((Get-BootTime) - $BootSlackSeconds)) { return 'it was written before the laptop last started' }
    if ($data -and ($data.pid -is [int] -or $data.pid -is [long]) -and $data.pid -gt 0) {
        $start = Get-ProcessStart ([int]$data.pid)
        if ($start -eq 'gone') { return "its process $($data.pid) is gone" }
        if ($null -ne $start -and $null -ne $data.started) {
            $claimed = $null
            try { $claimed = [double]$data.started } catch { $claimed = $null }
            if ($null -ne $claimed -and [math]::Abs($start - $claimed) -gt $StartSlackSeconds) {
                return "process $($data.pid) is now another program"
            }
        }
    }
    return $null
}

# -> the live holder as a short text, or $null when the lock is free.
function Get-Holder {
    $m = Read-Marker $LockPath
    if (-not $m) { return $null }
    if (((Get-Now) - $m.At) -ge $StaleSeconds) { return $null }
    if (Get-DeadReason $m.Data $m.At) { return $null }
    if ($m.Data) { return "$($m.Data.who): $($m.Data.what)" }
    return 'unknown'
}

function Test-OtherWaiting {
    $m = Read-Marker $WaitPath
    if (-not $m) { return $false }
    if (((Get-Now) - $m.At) -ge $WaitStaleSeconds) { return $false }
    if ($m.Data -and $m.Data.who -eq $Who) { return $false }
    return $true
}

function Test-Mine([string]$path) {
    $m = Read-Marker $path
    return ($m -and $m.Data -and $m.Data.who -eq $Who -and ((-not $m.Data.pid) -or $m.Data.pid -eq $PID))
}

function Remove-Mine([string]$path) {
    try { if (Test-Mine $path) { Remove-Item -LiteralPath $path -Force } } catch { }
}

function Get-LockBody {
    $body = [ordered]@{ who = $Who; what = $What; at = [int](Get-Now); pid = $PID }
    $start = Get-ProcessStart $PID
    if ($start -is [double]) { $body.started = [math]::Round($start, 1) }
    $body | ConvertTo-Json -Compress
}

# Creates the lock only if nobody else created one first. A dead or stale lock is replaced.
function Take-Lock {
    if (Get-Holder) { return $false }
    try {
        if (Test-Path -LiteralPath $LockPath) { Remove-Item -LiteralPath $LockPath -Force }
        $stream = [IO.File]::Open($LockPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
        try {
            $bytes = $Utf8NoBom.GetBytes((Get-LockBody))
            $stream.Write($bytes, 0, $bytes.Length)
        }
        finally { $stream.Dispose() }
        return $true
    }
    catch { return $false }
}

function Wait-L1 {
    $since = Get-Now
    $said = $false
    while (Test-Path -LiteralPath $L1Path) {
        $age = $null
        try { $age = (Get-Now) - (ConvertTo-Epoch (Get-Item -LiteralPath $L1Path).LastWriteTimeUtc) } catch { break }
        if ($age -gt $L1StaleSeconds) {
            Say ("l1.writing is {0:N0} minutes old: stale. Left as it is; going on." -f ($age / 60))
            return
        }
        if (((Get-Now) - $since) -ge $L1WaitSeconds) {
            Say "l1.writing is still there after $L1WaitSeconds s. Going on, as the rule allows."
            return
        }
        if (-not $said) { Say 'the laptop model is writing (l1.writing); waiting for it'; $said = $true }
        Start-Sleep -Seconds 1
    }
}

function Get-FreeGB {
    try { return [double](Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory / 1MB } catch { return $null }
}

function Add-Journal($record) {
    try {
        $dir = Split-Path -Parent $JournalPath
        if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        [IO.File]::AppendAllText($JournalPath, (($record | ConvertTo-Json -Compress) + "`n"), $Utf8NoBom)
    }
    catch { }
}

# A start with no end, whose process is gone, is a job that a crash or a power cut stopped.
function Report-Unfinished {
    if (-not (Test-Path -LiteralPath $JournalPath)) { return }
    $open = @{}
    foreach ($line in [IO.File]::ReadAllLines($JournalPath)) {
        if (-not $line.Trim()) { continue }
        try { $r = $line | ConvertFrom-Json } catch { continue }
        if ($r.event -eq 'start') { $open[$r.id] = $r } else { $open.Remove([string]$r.id) }
    }
    foreach ($r in $open.Values) {
        $start = if ($r.pid) { Get-ProcessStart ([int]$r.pid) } else { 'gone' }
        $alive = ($start -ne 'gone') -and (($null -eq $start) -or ([math]::Abs($start - [double]$r.started) -le $StartSlackSeconds))
        if ($alive) { continue }
        $when = [DateTimeOffset]::FromUnixTimeSeconds([long]$r.at).LocalDateTime.ToString('yyyy-MM-dd HH:mm:ss')
        Say "WARNING: an earlier heavy job did not finish: '$($r.what)', started $when. A crash or a power cut?"
        Add-Journal ([ordered]@{ event = 'unfinished'; id = $r.id; what = $r.what; at = [int](Get-Now) })
    }
}

# ---- main ----

Report-Unfinished

$deadline = (Get-Now) + $MaxWaitSeconds
$wroteWait = $false
$memSince = $null
while ($true) {
    $holder = Get-Holder
    $otherWaiting = Test-OtherWaiting
    if (-not $holder -and -not $otherWaiting) {
        $free = Get-FreeGB
        if ($null -ne $free -and $free -lt $MinFreeGB) {
            if ($null -eq $memSince) { $memSince = Get-Now }
            if (((Get-Now) - $memSince) -ge $MemWaitSeconds) {
                Say ("only {0:N1} GB of memory is free, and the job needs {1:N1}. Not started." -f $free, $MinFreeGB)
                Remove-Mine $WaitPath
                exit 126
            }
            Start-Sleep -Seconds ([math]::Min($PollSeconds, 5))
            continue
        }
        Wait-L1
        if (Take-Lock) { break }
        continue
    }
    if ((Get-Now) -ge $deadline) {
        Say "the heavy lock did not come free in $MaxWaitSeconds s. Not started."
        Remove-Mine $WaitPath
        exit 125
    }
    if (-not $otherWaiting) {
        $wait = [ordered]@{ who = $Who; what = $What; at = [int](Get-Now) } | ConvertTo-Json -Compress
        try { [IO.File]::WriteAllText($WaitPath, $wait, $Utf8NoBom); $wroteWait = $true } catch { }
    }
    if ($holder) { Say "heavy.lock is held by $holder; waiting" } else { Say 'another job is waiting for the lock; letting it go first' }
    Start-Sleep -Seconds $PollSeconds
}
if ($wroteWait) { Remove-Mine $WaitPath }

if (-not $Log) {
    $logDir = Join-Path $RepoRoot '.heavy\logs'
    if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
    $slug = ($What -replace '[^A-Za-z0-9]+', '-').Trim('-')
    $Log = Join-Path $logDir ("{0}-{1}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'), $slug)
}

$jobId = [guid]::NewGuid().ToString('N').Substring(0, 12)
$myStart = Get-ProcessStart $PID
Add-Journal ([ordered]@{ event = 'start'; id = $jobId; what = $What; command = $Command; at = [int](Get-Now); pid = $PID; started = $myStart })
Say "lock taken for '$What'. Log: $Log"

$exitCode = 1
$began = Get-Now
try {
    # A child of a below-normal process starts below normal, and so do its own children.
    try { (Get-Process -Id $PID).PriorityClass = 'BelowNormal' } catch { }

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $env:ComSpec
    $psi.Arguments = '/d /s /c "' + $Command + ' >> "' + $Log + '" 2>&1"'
    $psi.WorkingDirectory = $WorkDir
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $proc = [System.Diagnostics.Process]::Start($psi)

    $lastBeat = Get-Now
    $timedOut = $false
    while (-not $proc.WaitForExit(500)) {
        $now = Get-Now
        if (($now - $lastBeat) -ge $BeatSeconds) {
            $lastBeat = $now
            try { if (Test-Mine $LockPath) { [IO.File]::WriteAllText($LockPath, (Get-LockBody), $Utf8NoBom) } } catch { }
        }
        if (($now - $began) -ge $TimeoutSeconds) {
            $timedOut = $true
            Say "the job passed its limit of $TimeoutSeconds s. Stopping it."
            & taskkill.exe /PID $proc.Id /T /F | Out-Null
            $null = $proc.WaitForExit(15000)
            break
        }
    }
    if ($timedOut) { $exitCode = 124 } else { $proc.WaitForExit(); $exitCode = $proc.ExitCode }
}
finally {
    if ($Gradle) {
        try {
            $stop = New-Object System.Diagnostics.ProcessStartInfo
            $stop.FileName = $env:ComSpec
            $stop.Arguments = '/d /s /c ".\gradlew.bat --stop >> "' + $Log + '" 2>&1"'
            $stop.WorkingDirectory = $WorkDir
            $stop.UseShellExecute = $false
            $stop.CreateNoWindow = $true
            $sp = [System.Diagnostics.Process]::Start($stop)
            if (-not $sp.WaitForExit(120000)) {
                & taskkill.exe /PID $sp.Id /T /F | Out-Null
                Say 'gradlew --stop did not return in 120 s and was stopped'
            }
            elseif ($sp.ExitCode -eq 0) { Say 'Gradle daemon stopped' }
            else { Say "gradlew --stop failed with exit code $($sp.ExitCode); see the log" }
        }
        catch { Say "could not stop the Gradle daemon: $($_.Exception.Message)" }
    }
    Remove-Mine $LockPath
    $seconds = [math]::Round((Get-Now) - $began, 1)
    Add-Journal ([ordered]@{ event = 'end'; id = $jobId; exit = $exitCode; seconds = $seconds; at = [int](Get-Now) })
    Say "lock given back. Exit code $exitCode after $seconds s."
}
exit $exitCode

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
    [int]$BeatSeconds = 240,
    # A pause between judging the lock free and taking it. Only the tests use it.
    [int]$TakePauseMilliseconds = 0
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

# The job runs inside a Windows job object that is killed when its last handle closes. This
# script holds the only handle, so when the script ends, or is killed, every process of the job
# ends with it. A build can then never outlive its lock.
if (-not ('Geeg.HeavyJob' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;

namespace Geeg {
    public sealed class RunningJob {
        public IntPtr Job;
        public IntPtr Process;
        public uint Pid;
        public bool Contained;
    }

    public static class HeavyJob {
        [StructLayout(LayoutKind.Sequential)]
        struct BASIC_LIMITS {
            public long PerProcessUserTimeLimit, PerJobUserTimeLimit;
            public uint LimitFlags;
            public UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize;
            public uint ActiveProcessLimit;
            public UIntPtr Affinity;
            public uint PriorityClass, SchedulingClass;
        }
        [StructLayout(LayoutKind.Sequential)]
        struct IO_COUNTERS { public ulong A, B, C, D, E, F; }
        [StructLayout(LayoutKind.Sequential)]
        struct EXTENDED_LIMITS {
            public BASIC_LIMITS Basic;
            public IO_COUNTERS Io;
            public UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed;
        }
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct STARTUPINFO {
            public int cb;
            public string lpReserved, lpDesktop, lpTitle;
            public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
            public short wShowWindow, cbReserved2;
            public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
        }
        [StructLayout(LayoutKind.Sequential)]
        struct PROCESS_INFORMATION { public IntPtr hProcess, hThread; public uint dwProcessId, dwThreadId; }

        [DllImport("kernel32.dll")] public static extern ulong GetTickCount64();
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] static extern IntPtr CreateJobObjectW(IntPtr attributes, string name);
        [DllImport("kernel32.dll", SetLastError = true)] static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref EXTENDED_LIMITS info, uint length);
        [DllImport("kernel32.dll", SetLastError = true)] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
        [DllImport("kernel32.dll", SetLastError = true)] static extern bool TerminateJobObject(IntPtr job, uint exitCode);
        [DllImport("kernel32.dll", SetLastError = true)] static extern bool TerminateProcess(IntPtr process, uint exitCode);
        [DllImport("kernel32.dll", SetLastError = true)] static extern bool CloseHandle(IntPtr handle);
        [DllImport("kernel32.dll", SetLastError = true)] static extern uint ResumeThread(IntPtr thread);
        [DllImport("kernel32.dll", SetLastError = true)] static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
        [DllImport("kernel32.dll", SetLastError = true)] static extern bool GetExitCodeProcess(IntPtr process, out uint code);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
        static extern bool CreateProcessW(string application, StringBuilder commandLine, IntPtr processAttributes, IntPtr threadAttributes,
            bool inheritHandles, uint flags, IntPtr environment, string directory, ref STARTUPINFO startup, out PROCESS_INFORMATION information);

        // Starts the command line hidden, at below-normal priority, inside its own job object.
        public static RunningJob Start(string commandLine, string directory) {
            const uint SUSPENDED = 0x4, NO_WINDOW = 0x08000000, BELOW_NORMAL = 0x4000;
            var running = new RunningJob();
            running.Job = CreateJobObjectW(IntPtr.Zero, null);
            var limits = new EXTENDED_LIMITS();
            limits.Basic.LimitFlags = 0x2000; // kill every process of the job when the job closes
            bool armed = running.Job != IntPtr.Zero && SetInformationJobObject(running.Job, 9, ref limits, (uint)Marshal.SizeOf(typeof(EXTENDED_LIMITS)));
            var startup = new STARTUPINFO();
            startup.cb = Marshal.SizeOf(typeof(STARTUPINFO));
            PROCESS_INFORMATION made;
            // Suspended, so that it is in the job before it can start a child.
            if (!CreateProcessW(null, new StringBuilder(commandLine), IntPtr.Zero, IntPtr.Zero, false, SUSPENDED | NO_WINDOW | BELOW_NORMAL, IntPtr.Zero, directory, ref startup, out made)) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "the job could not be started");
            }
            running.Process = made.hProcess;
            running.Pid = made.dwProcessId;
            running.Contained = armed && AssignProcessToJobObject(running.Job, made.hProcess);
            ResumeThread(made.hThread);
            CloseHandle(made.hThread);
            return running;
        }

        public static bool WaitForExit(RunningJob running, uint milliseconds) {
            return WaitForSingleObject(running.Process, milliseconds) == 0;
        }

        public static int ExitCode(RunningJob running) {
            uint code;
            return GetExitCodeProcess(running.Process, out code) ? unchecked((int)code) : 1;
        }

        // Ends every process of the job, and waits for the first one to be gone.
        public static bool Stop(RunningJob running, uint waitMilliseconds) {
            if (running.Contained) { TerminateJobObject(running.Job, 1); } else { TerminateProcess(running.Process, 1); }
            return WaitForSingleObject(running.Process, waitMilliseconds) == 0;
        }

        // Closing the job ends whatever is still in it, such as a Gradle daemon.
        public static void Close(RunningJob running) {
            if (running.Process != IntPtr.Zero) { CloseHandle(running.Process); running.Process = IntPtr.Zero; }
            if (running.Job != IntPtr.Zero) { CloseHandle(running.Job); running.Job = IntPtr.Zero; }
        }
    }
}
'@
}

function Say([string]$text) { Write-Output ("[heavy {0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $text) }
function Get-Now { [double]([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()) / 1000 }
function Get-BootTime { (Get-Now) - ([double][Geeg.HeavyJob]::GetTickCount64() / 1000) }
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

# Creates the lock only if nobody else created one first. A dead or stale lock is replaced, but
# only if it is still the same file that was judged dead: a lock another job took in the meantime
# is never deleted.
function Take-Lock {
    $judged = $null
    if (Test-Path -LiteralPath $LockPath) {
        try { $judged = [IO.File]::ReadAllBytes($LockPath) } catch { return $false }
    }
    if (Get-Holder) { return $false }
    if ($TakePauseMilliseconds -gt 0) { Start-Sleep -Milliseconds $TakePauseMilliseconds }
    try {
        if ($null -ne $judged) {
            $now = $null
            try { $now = [IO.File]::ReadAllBytes($LockPath) } catch [IO.FileNotFoundException] { $now = $null }
            if ($null -ne $now) {
                if ([Convert]::ToBase64String($now) -ne [Convert]::ToBase64String($judged)) { return $false }
                Remove-Item -LiteralPath $LockPath -Force
            }
        }
        elseif (Test-Path -LiteralPath $LockPath) { return $false }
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

$exitCode = 1
$began = Get-Now
$jobId = [guid]::NewGuid().ToString('N').Substring(0, 12)
$running = $null

function Start-Contained([string]$line) {
    $job = [Geeg.HeavyJob]::Start($env:ComSpec + ' /d /s /c "' + $line + ' >> "' + $Log + '" 2>&1"', $WorkDir)
    if (-not $job.Contained) { Say 'the job could not be put in a job object; it is stopped by its process only' }
    return $job
}

try {
    if (-not $Log) {
        $logDir = Join-Path $RepoRoot '.heavy\logs'
        if (-not (Test-Path -LiteralPath $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
        $slug = ($What -replace '[^A-Za-z0-9]+', '-').Trim('-')
        $Log = Join-Path $logDir ("{0}-{1}.log" -f (Get-Date -Format 'yyyyMMdd-HHmmss'), $slug)
    }
    Add-Journal ([ordered]@{ event = 'start'; id = $jobId; what = $What; command = $Command; at = [int](Get-Now); pid = $PID; started = (Get-ProcessStart $PID) })
    Say "lock taken for '$What'. Log: $Log"

    $running = Start-Contained $Command
    $lastBeat = Get-Now
    $timedOut = $false
    while (-not [Geeg.HeavyJob]::WaitForExit($running, 500)) {
        $now = Get-Now
        if (($now - $lastBeat) -ge $BeatSeconds) {
            $lastBeat = $now
            try { if (Test-Mine $LockPath) { [IO.File]::WriteAllText($LockPath, (Get-LockBody), $Utf8NoBom) } } catch { }
        }
        if (($now - $began) -ge $TimeoutSeconds) {
            $timedOut = $true
            Say "the job passed its limit of $TimeoutSeconds s. Stopping it."
            break
        }
    }
    if ($timedOut) { $exitCode = 124 } else { $exitCode = [Geeg.HeavyJob]::ExitCode($running) }
}
finally {
    # Nothing of the job may still run when the lock is given back: not after a time limit, and
    # not when this script is stopped from outside.
    $stillRuns = $false
    if ($running) {
        if (-not [Geeg.HeavyJob]::WaitForExit($running, 0)) {
            if (-not [Geeg.HeavyJob]::Stop($running, 30000)) { $stillRuns = $true }
        }
    }
    if ($Gradle) {
        $stop = $null
        try {
            $stop = Start-Contained '.\gradlew.bat --stop'
            if (-not [Geeg.HeavyJob]::WaitForExit($stop, 120000)) {
                [void][Geeg.HeavyJob]::Stop($stop, 10000)
                Say 'gradlew --stop did not return in 120 s and was stopped'
            }
            elseif ([Geeg.HeavyJob]::ExitCode($stop) -eq 0) { Say 'Gradle daemon stopped' }
            else { Say "gradlew --stop failed with exit code $([Geeg.HeavyJob]::ExitCode($stop)); see the log" }
        }
        catch { Say "could not stop the Gradle daemon: $($_.Exception.Message)" }
        finally { if ($stop) { [Geeg.HeavyJob]::Close($stop) } }
    }
    if ($running) { [Geeg.HeavyJob]::Close($running) }
    $seconds = [math]::Round((Get-Now) - $began, 1)
    Add-Journal ([ordered]@{ event = 'end'; id = $jobId; exit = $exitCode; seconds = $seconds; at = [int](Get-Now) })
    if ($stillRuns) {
        # The lock stays, so no other job starts beside this one. It goes stale by itself.
        Say "the job could not be stopped. The lock is left in place. Exit code $exitCode after $seconds s."
    }
    else {
        Remove-Mine $LockPath
        Say "lock given back. Exit code $exitCode after $seconds s."
    }
}
exit $exitCode

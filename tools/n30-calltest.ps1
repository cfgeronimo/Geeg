# Recorded call questions for the N30 (de55e241): the laptop side of app/src/main/java/app/geeg/call/CallTest.kt.
# See tools/calltest/README.md. Questions come from tools/calltest/ladder.jsonl (made up; nothing about cfg).
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\n30-calltest.ps1 -Batch b1 [-Levels 1-2]
#       makes D:\Geeg\calltest\<batch>\ with one WAV per question (Piper, the say.ps1 voice, 16 kHz mono 16-bit)
#       and run.json. Nothing on the phone changes.
#   ... -Batch b1 -Push    also copies the WAVs and run.json into Geeg's files/calltest/ (root), after checking
#                          that no call is running. Start the call within 15 minutes (long-press power).
#   ... -Batch b1 -Pull    pulls files/calltest/results.jsonl into D:\Geeg\calltest\<batch>\, deletes the WAVs
#                          and run files from the phone, and prints a summary per level.
# Runs hidden; holds no secrets.
param(
    [Parameter(Mandatory)][string]$Batch,
    [string]$Levels = "1-2",
    [switch]$Push,
    [switch]$Pull,
    [string]$Serial = "de55e241",
    [string]$Root = "D:\Geeg\calltest"
)
# Continue, not Stop: Windows PowerShell 5.1 turns any stderr line of piper.exe or adb into a fatal error under Stop.
# Real failures are checked and thrown explicitly below.
$ErrorActionPreference = "Continue"
if ($Batch -notmatch '^[A-Za-z0-9_-]+$') { throw "batch name: letters, digits, - and _ only" }
$adb = "C:\Android\sdk\platform-tools\adb.exe"
$piperDir = "C:\Tools\say-needed\piper"
$piper = Join-Path $piperDir "piper\piper.exe"
$voice = Join-Path $piperDir "voices\en_US-kristin-medium.onnx"
$ladder = Join-Path $PSScriptRoot "calltest\ladder.jsonl"
$dir = Join-Path $Root $Batch
$phoneDir = "/data/data/app.geeg/files/calltest"
$events = "C:\Geeg\crash_events.log"
function Log-Event([string]$m) {
    try { $s = [IO.File]::AppendText($events); $s.WriteLine("$((Get-Date).ToString('yyyy-MM-dd HH:mm:ss')) n30-calltest $m"); $s.Close() } catch { }
}
function Su([string]$cmd) { & $adb -s $Serial shell "su -c '$cmd'" }

Add-Type -TypeDefinition @"
using System; using System.IO;
public static class CallWav {
    // Reads a PCM 16-bit mono WAV, resamples it (linear) to 16 kHz and writes a plain 44-byte-header WAV.
    public static double To16k(string src, string dst) {
        byte[] b = File.ReadAllBytes(src);
        if (b.Length < 44 || System.Text.Encoding.ASCII.GetString(b, 0, 4) != "RIFF") throw new Exception("not a WAV: " + src);
        int at = 12, ch = 0, rate = 0, bits = 0, dataAt = -1, dataLen = 0;
        while (at + 8 <= b.Length) {
            string id = System.Text.Encoding.ASCII.GetString(b, at, 4); int size = BitConverter.ToInt32(b, at + 4);
            if (id == "fmt ") { ch = BitConverter.ToInt16(b, at + 10); rate = BitConverter.ToInt32(b, at + 12); bits = BitConverter.ToInt16(b, at + 22); }
            if (id == "data") { dataAt = at + 8; dataLen = Math.Min(size, b.Length - dataAt); break; }
            at += 8 + size + (size & 1);
        }
        if (dataAt < 0 || ch != 1 || bits != 16) throw new Exception("need mono 16-bit, got " + ch + " ch " + bits + " bit");
        int n = dataLen / 2; short[] s = new short[n];
        for (int i = 0; i < n; i++) s[i] = BitConverter.ToInt16(b, dataAt + i * 2);
        int m = (int)((long)n * 16000 / rate); short[] o = new short[m];
        for (int i = 0; i < m; i++) {
            double p = (double)i * rate / 16000; int k = (int)p; double f = p - k;
            int a = s[Math.Min(k, n - 1)], c = s[Math.Min(k + 1, n - 1)];
            o[i] = (short)Math.Round(a + (c - a) * f);
        }
        using (var w = new BinaryWriter(File.Create(dst))) {
            w.Write(System.Text.Encoding.ASCII.GetBytes("RIFF")); w.Write(36 + m * 2); w.Write(System.Text.Encoding.ASCII.GetBytes("WAVEfmt "));
            w.Write(16); w.Write((short)1); w.Write((short)1); w.Write(16000); w.Write(32000); w.Write((short)2); w.Write((short)16);
            w.Write(System.Text.Encoding.ASCII.GetBytes("data")); w.Write(m * 2);
            foreach (short v in o) w.Write(v);
        }
        return m / 16000.0;
    }
}
"@

if ($Pull) {
    if ((& $adb -s $Serial get-state 2>$null) -ne "device") { throw "N30 $Serial is not on adb" }
    New-Item -ItemType Directory -Force $dir | Out-Null
    $out = Join-Path $dir "results.jsonl"
    Su "cat $phoneDir/results.jsonl 2>/dev/null" | Set-Content -Encoding utf8 $out
    Su "rm -f $phoneDir/*.wav $phoneDir/run.json $phoneDir/run.used.json $phoneDir/results.jsonl" | Out-Null
    $rows = @(Get-Content -Encoding utf8 $out | Where-Object { $_.Trim() } | ForEach-Object { $_ | ConvertFrom-Json } | Where-Object { $_.batch -eq $Batch })
    if ($rows.Count -eq 0) { Write-Output "No results for batch $Batch (the call may not have taken the run)."; Log-Event "pull ${Batch}: no results"; exit 1 }
    function Median($xs) { $v = @($xs | Where-Object { $_ -ne $null } | ForEach-Object { [double]$_ } | Sort-Object); if ($v.Count -eq 0) { return "-" }; $h = [int][math]::Floor($v.Count / 2); if ($v.Count % 2) { $v[$h] } else { ($v[$h - 1] + $v[$h]) / 2 } }
    Write-Output "Batch $Batch : $($rows.Count) answers (results in $out)"
    Write-Output ("{0,-6} {1,-8} {2,-9} {3,-16} {4,-20} {5,-12}" -f "level", "pass", "timeouts", "first sound ms", "first answer said ms", "total ms")
    foreach ($g in ($rows | Group-Object level | Sort-Object { [int]$_.Name })) {
        $judged = @($g.Group | Where-Object { @($_.expect).Count -gt 0 })
        Write-Output ("{0,-6} {1,-8} {2,-9} {3,-16} {4,-20} {5,-12}" -f $g.Name, "$(@($judged | Where-Object pass).Count)/$($judged.Count)",
            @($g.Group | Where-Object timed_out).Count, (Median $g.Group.first_sound_ms), (Median $g.Group.first_answer_said_ms), (Median $g.Group.total_ms))
    }
    $open = @($rows | Where-Object { @($_.expect).Count -eq 0 })
    if ($open.Count) { Write-Output "$($open.Count) answer(s) have no expected words: judge them by reading results.jsonl." }
    Log-Event "pull ${Batch}: $($rows.Count) answers, $(@($rows | Where-Object pass).Count) passed"
    exit 0
}

# Make the batch: one WAV per question in the chosen levels, and run.json.
$lo, $hi = if ($Levels -match '^(\d)-(\d)$') { [int]$Matches[1], [int]$Matches[2] } elseif ($Levels -match '^\d$') { [int]$Levels, [int]$Levels } else { throw "-Levels like 1-2 or 3" }
$cases = @(Get-Content -Encoding utf8 $ladder | Where-Object { $_.Trim() } | ForEach-Object { $_ | ConvertFrom-Json } | Where-Object { $_.level -ge $lo -and $_.level -le $hi })
if ($cases.Count -eq 0) { throw "no ladder questions in levels $Levels" }
New-Item -ItemType Directory -Force $dir | Out-Null
$tmp = Join-Path $env:TEMP "calltest-piper.wav"
$list = foreach ($c in $cases) {
    if ($c.id -notmatch '^[A-Za-z0-9_-]+$') { throw "bad id $($c.id)" }
    Remove-Item $tmp -ErrorAction SilentlyContinue
    # Same voice and pace as say.ps1; no softening, the clip goes straight into the call's hearing.
    $c.text | & $piper --model $voice --length_scale 1.15 --sentence_silence 0.1 --output_file $tmp 2>$null | Out-Null
    if (-not (Test-Path $tmp) -or (Get-Item $tmp).Length -lt 1000) { throw "Piper made no audio for $($c.id)" }
    $wav = "$($c.id).wav"
    $secs = [CallWav]::To16k($tmp, (Join-Path $dir $wav))
    Write-Output ("{0}  level {1}  {2:N1} s  {3}" -f $c.id, $c.level, $secs, $c.text) | Out-Host
    [ordered]@{ id = $c.id; level = [int]$c.level; wav = $wav; expect = @($c.expect); wait_s = $(if ($c.level -ge 4) { 90 } else { 45 }) }
}
Remove-Item $tmp -ErrorAction SilentlyContinue
$run = [ordered]@{ batch = $Batch; cases = @($list) } | ConvertTo-Json -Depth 5
[IO.File]::WriteAllText((Join-Path $dir "run.json"), $run, (New-Object Text.UTF8Encoding $false))
Write-Output "Batch $Batch : $($cases.Count) questions, levels $Levels, in $dir"

if ($Push) {
    if ((& $adb -s $Serial get-state 2>$null) -ne "device") { throw "N30 $Serial is not on adb" }
    if ((& $adb -s $Serial shell "dumpsys activity services app.geeg | grep -c CallService") -ne "0") { throw "a Geeg call is running: not pushing" }
    $owner = (Su "stat -c %u /data/data/app.geeg/files").Trim()
    if ($owner -notmatch '^\d+$') { throw "could not read Geeg's uid" }
    & $adb -s $Serial shell "rm -rf /data/local/tmp/calltest && mkdir -p /data/local/tmp/calltest" | Out-Null
    Get-ChildItem $dir -Filter *.wav | ForEach-Object { & $adb -s $Serial push $_.FullName /data/local/tmp/calltest/ 2>&1 | Out-Null }
    & $adb -s $Serial push (Join-Path $dir "run.json") /data/local/tmp/calltest/ 2>&1 | Out-Null
    # run.json last, so the call never sees it before its WAVs are there.
    Su "mkdir -p $phoneDir && rm -f $phoneDir/*.wav $phoneDir/run.used.json && cp /data/local/tmp/calltest/*.wav $phoneDir/ && cp /data/local/tmp/calltest/run.json $phoneDir/run.json && chown -R ${owner}:${owner} $phoneDir && chmod 700 $phoneDir && restorecon -R $phoneDir && rm -rf /data/local/tmp/calltest" | Out-Null
    $n = (Su "ls $phoneDir | grep -c wav").Trim()
    Write-Output "Pushed $n WAVs and run.json to $phoneDir (owner $owner). Start the call within 15 minutes."
    Log-Event "push ${Batch}: $n questions, levels $Levels"
}

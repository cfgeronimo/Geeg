# Recorded call questions for the N30 (de55e241): the laptop side of app/src/main/java/app/geeg/call/CallTest.kt.
# See tools/calltest/README.md. Questions come from tools/calltest/ladder.jsonl or noise.jsonl (made up; nothing
# about cfg; no real recordings).
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\n30-calltest.ps1 -Batch b1 [-Levels 1-2] [-Set ladder|noise]
#       makes D:\Geeg\calltest\<batch>\ with one WAV per question (Piper, the say.ps1 voice, 16 kHz mono 16-bit)
#       and run.json. Nothing on the phone changes.
#       -Set noise reads noise.jsonl: "noisy" cases get generated pink noise 10 dB under the speech, "talk" cases a
#       second Piper voice reading an unrelated made-up sentence 6 dB under (both levels taken over their louder
#       20 ms frames, so pauses don't count).
#   ... -Batch b1 -Push    also copies the WAVs and run.json into Geeg's files/calltest/ (root), after checking
#                          that no call is running. Start the call within 15 minutes (long-press power).
#   ... -Batch b1 -Pull    pulls files/calltest/results.jsonl into D:\Geeg\calltest\<batch>\, deletes the WAVs
#                          and run files from the phone, prints a summary per level and writes
#                          evalloop-results.jsonl (one line per case) for the swarm's eval loop.
# Runs hidden; holds no secrets.
param(
    [Parameter(Mandatory)][string]$Batch,
    [string]$Levels = "1-2",
    [ValidateSet("ladder", "noise", "conductor", "agent", "research")][string]$Set = "ladder",
    # The Geegee build of the same code keeps its own files; -Set conductor is its question list
    # (status, a hand-off to the laptop, a check-in: COMMANDS.md section 21).
    [ValidateSet("app.geeg", "app.geegee")][string]$Package = "app.geeg",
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
# The background talker: a different Piper voice, so the two are easy to tell apart.
$talkVoice = Join-Path $piperDir "voices\en_US-ljspeech-medium.onnx"
$talkLine = "The blue kettle by the window was finally fixed last Tuesday, so the neighbours can come round for tea again on Sunday afternoon."
$list = Join-Path $PSScriptRoot "calltest\$Set.jsonl"
$dir = Join-Path $Root $Batch
$phoneDir = "/data/data/$Package/files/calltest"
$events = "C:\Geeg\crash_events.log"
function Log-Event([string]$m) {
    try { $s = [IO.File]::AppendText($events); $s.WriteLine("$((Get-Date).ToString('yyyy-MM-dd HH:mm:ss')) n30-calltest $m"); $s.Close() } catch { }
}
function Su([string]$cmd) { & $adb -s $Serial shell "su -c '$cmd'" }

Add-Type -TypeDefinition @"
using System; using System.IO;
public static class CallWav {
    // Reads a PCM 16-bit mono WAV and resamples it (linear) to 16 kHz.
    public static short[] Load16k(string src) {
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
        return o;
    }

    // Writes a plain 44-byte-header WAV, 16 kHz mono 16-bit; returns its length in seconds.
    public static double Save(string dst, short[] o) {
        int m = o.Length;
        using (var w = new BinaryWriter(File.Create(dst))) {
            w.Write(System.Text.Encoding.ASCII.GetBytes("RIFF")); w.Write(36 + m * 2); w.Write(System.Text.Encoding.ASCII.GetBytes("WAVEfmt "));
            w.Write(16); w.Write((short)1); w.Write((short)1); w.Write(16000); w.Write(32000); w.Write((short)2); w.Write((short)16);
            w.Write(System.Text.Encoding.ASCII.GetBytes("data")); w.Write(m * 2);
            foreach (short v in o) w.Write(v);
        }
        return m / 16000.0;
    }

    static double Rms(double[] x, int from, int to) {
        double s = 0; int n = 0;
        for (int i = Math.Max(0, from); i < Math.Min(x.Length, to); i++) { s += x[i] * x[i]; n++; }
        return n == 0 ? 0 : Math.Sqrt(s / n);
    }

    // Level of a sound: RMS over its louder parts only (20 ms frames above a tenth of the peak frame), so
    // pauses don't count. Used for the speech and for the bed alike, so the gap between them is the SNR.
    static double ActiveRms(double[] d) {
        int f = 320; var frames = new System.Collections.Generic.List<double>();
        for (int i = 0; i + f <= d.Length; i += f) frames.Add(Rms(d, i, i + f));
        if (frames.Count == 0) return Rms(d, 0, d.Length);
        double top = 0; foreach (var r in frames) top = Math.Max(top, r);
        double sum = 0; int n = 0; foreach (var r in frames) if (r > top / 10) { sum += r * r; n++; }
        return Math.Sqrt(sum / Math.Max(1, n));
    }

    // Puts [bed] under [speech] at [snrDb] below the speech level, with [leadMs] of bed before and after the
    // speech. Scales the whole mix down if it would clip; returns the mix.
    public static short[] Mix(short[] speech, double[] bed, double snrDb, int leadMs) {
        int lead = leadMs * 16;
        int n = speech.Length + 2 * lead;
        double[] mix = new double[n];
        double bedRms = ActiveRms(bed);
        double want = ActiveRms(ToDouble(speech)) / Math.Pow(10, snrDb / 20);
        double g = bedRms > 0 ? want / bedRms : 0;
        for (int i = 0; i < n; i++) mix[i] = bed[i % bed.Length] * g;
        for (int i = 0; i < speech.Length; i++) mix[lead + i] += speech[i];
        double peak = 1; foreach (var v in mix) peak = Math.Max(peak, Math.Abs(v));
        double k = peak > 32000 ? 32000 / peak : 1;
        short[] o = new short[n];
        for (int i = 0; i < n; i++) o[i] = (short)Math.Round(mix[i] * k);
        return o;
    }

    // Pink noise (Paul Kellet's filter on white noise), fixed seed so every batch gets the same bed.
    public static double[] Pink(int samples, int seed) {
        var r = new Random(seed); double b0 = 0, b1 = 0, b2 = 0, b3 = 0, b4 = 0, b5 = 0, b6 = 0;
        double[] o = new double[samples];
        for (int i = 0; i < samples; i++) {
            double w = r.NextDouble() * 2 - 1;
            b0 = 0.99886 * b0 + w * 0.0555179; b1 = 0.99332 * b1 + w * 0.0750759; b2 = 0.96900 * b2 + w * 0.1538520;
            b3 = 0.86650 * b3 + w * 0.3104856; b4 = 0.55000 * b4 + w * 0.5329522; b5 = -0.7616 * b5 - w * 0.0168980;
            o[i] = b0 + b1 + b2 + b3 + b4 + b5 + b6 + w * 0.5362; b6 = w * 0.115926;
        }
        return o;
    }

    public static double[] ToDouble(short[] s) { return Array.ConvertAll(s, v => (double)v); }
    public static int Peak(short[] s) { int p = 0; foreach (var v in s) p = Math.Max(p, Math.Abs((int)v)); return p; }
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
    # One line per case for the swarm's eval loop.
    $eval = foreach ($r in $rows) {
        [ordered]@{ case = $r.id; trial = 1; phone = "N30-calltest"; answer = $r.answer; ms = $r.total_ms; first_token_ms = $r.first_answer_said_ms } | ConvertTo-Json -Compress
    }
    [IO.File]::WriteAllLines((Join-Path $dir "evalloop-results.jsonl"), [string[]]$eval, (New-Object Text.UTF8Encoding $false))
    function Median($xs) { $v = @($xs | Where-Object { $_ -ne $null } | ForEach-Object { [double]$_ } | Sort-Object); if ($v.Count -eq 0) { return "-" }; $h = [int][math]::Floor($v.Count / 2); if ($v.Count % 2) { $v[$h] } else { ($v[$h - 1] + $v[$h]) / 2 } }
    Write-Output "Batch $Batch : $($rows.Count) answers (results in $out; evalloop-results.jsonl beside it)"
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

function Speak([string]$text, [string]$model, [string]$tmp) {
    Remove-Item $tmp -ErrorAction SilentlyContinue
    # Same pace as say.ps1; no softening, the clip goes straight into the call's hearing.
    $text | & $piper --model $model --length_scale 1.15 --sentence_silence 0.1 --output_file $tmp 2>$null | Out-Null
    if (-not (Test-Path $tmp) -or (Get-Item $tmp).Length -lt 1000) { throw "Piper made no audio for: $text" }
    return , [CallWav]::Load16k($tmp)
}

# Make the batch: one WAV per question in the chosen levels, and run.json.
$lo, $hi = if ($Levels -match '^(\d)-(\d)$') { [int]$Matches[1], [int]$Matches[2] } elseif ($Levels -match '^\d$') { [int]$Levels, [int]$Levels } else { throw "-Levels like 1-2 or 3" }
$cases = @(Get-Content -Encoding utf8 $list | Where-Object { $_.Trim() } | ForEach-Object { $_ | ConvertFrom-Json } | Where-Object { $_.level -ge $lo -and $_.level -le $hi })
if ($cases.Count -eq 0) { throw "no questions in levels $Levels of $list" }
New-Item -ItemType Directory -Force $dir | Out-Null
$tmp = Join-Path $env:TEMP "calltest-piper.wav"
$talk = $null
$runCases = foreach ($c in $cases) {
    if ($c.id -notmatch '^[A-Za-z0-9_-]+$') { throw "bad id $($c.id)" }
    $speech = Speak $c.text $voice $tmp
    $mixNote = ""
    switch ("$($c.noise)") {
        "noisy" { $speech = [CallWav]::Mix($speech, [CallWav]::Pink($speech.Length + 16000, 7), 10, 500); $mixNote = " (pink noise, 10 dB)" }
        "talk" {
            if ($null -eq $talk) { $talk = [CallWav]::ToDouble((Speak $talkLine $talkVoice $tmp)) }
            $speech = [CallWav]::Mix($speech, $talk, 6, 300); $mixNote = " (second voice, 6 dB)"
        }
        "" { }
        default { throw "unknown noise '$($c.noise)' in $($c.id)" }
    }
    $wav = "$($c.id).wav"
    $secs = [CallWav]::Save((Join-Path $dir $wav), $speech)
    Write-Output ("{0}  level {1}  {2:N1} s  peak {3}{4}  {5}" -f $c.id, $c.level, $secs, [CallWav]::Peak($speech), $mixNote, $c.text) | Out-Host
    [ordered]@{ id = $c.id; level = [int]$c.level; wav = $wav; expect = @($c.expect); wait_s = $(if ($c.level -ge 4) { 90 } else { 45 }) }
}
Remove-Item $tmp -ErrorAction SilentlyContinue
$run = [ordered]@{ batch = $Batch; cases = @($runCases) } | ConvertTo-Json -Depth 5
[IO.File]::WriteAllText((Join-Path $dir "run.json"), $run, (New-Object Text.UTF8Encoding $false))
Write-Output "Batch $Batch : $($cases.Count) questions ($Set), levels $Levels, in $dir"

if ($Push) {
    if ((& $adb -s $Serial get-state 2>$null) -ne "device") { throw "N30 $Serial is not on adb" }
    if ((& $adb -s $Serial shell "dumpsys activity services $Package | grep -c CallService") -ne "0") { throw "a call is running in ${Package}: not pushing" }
    $owner = (Su "stat -c %u /data/data/$Package/files").Trim()
    if ($owner -notmatch '^\d+$') { throw "could not read the uid of $Package" }
    & $adb -s $Serial shell "rm -rf /data/local/tmp/calltest && mkdir -p /data/local/tmp/calltest" | Out-Null
    Get-ChildItem $dir -Filter *.wav | ForEach-Object { & $adb -s $Serial push $_.FullName /data/local/tmp/calltest/ 2>&1 | Out-Null }
    & $adb -s $Serial push (Join-Path $dir "run.json") /data/local/tmp/calltest/ 2>&1 | Out-Null
    # run.json last, so the call never sees it before its WAVs are there.
    Su "mkdir -p $phoneDir && rm -f $phoneDir/*.wav $phoneDir/run.used.json && cp /data/local/tmp/calltest/*.wav $phoneDir/ && cp /data/local/tmp/calltest/run.json $phoneDir/run.json && chown -R ${owner}:${owner} $phoneDir && chmod 700 $phoneDir && restorecon -R $phoneDir && rm -rf /data/local/tmp/calltest" | Out-Null
    $n = (Su "ls $phoneDir | grep -c wav").Trim()
    Write-Output "Pushed $n WAVs and run.json to $phoneDir (owner $owner). Start the call within 15 minutes."
    Log-Event "push ${Batch}: $n questions ($Set), levels $Levels"
}

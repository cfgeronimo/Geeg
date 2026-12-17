# Backs up Geeg's data from the OnePlus N30 (serial de55e241) to D:\Geeg\backups\n30\.
# Run it before every install; the install goes ahead only when this exits 0. It takes a new backup
# at most once every 12 hours (-MaxAgeHours), unless a database version changes. It only reads the
# phone, except a temporary tar and file list in /data/local/tmp (deleted after), and after a new
# checked backup it writes the time to files/last_backup.txt (Geeg's Diagnostics tab reads it).
# Holds no secrets.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\n30-backup.ps1 [-Commit <installed commit>]
#       [-Target <commit about to be installed, default HEAD>] [-SchemaChange] [-Full] [-RestoreTest]
#
# Only as much as needed (cfg, Dec 16: "Make sure we don't take a backup if it's not necessary"):
# every verified backup saves a manifest (size, mtime, path) of exactly the files its tar covers.
#   REUSE    the phone's files match the newest verified backup: no new backup; it covers the install.
#   CHANGED  some files changed: a new folder with only the changed files (app-data.tar), the ones
#            gone (DELETED.txt) and the backup it builds on (BASE.txt); checked as the whole chain.
#   FULL     no verified backup with a manifest, -Full or -SchemaChange, or the install changes a
#            database version (a SQLiteOpenHelper version differs between the installed commit and
#            -Target): everything, as before.
# Every case logs one line to C:\Geeg\crash_events.log. RESTORE.txt in each folder says how to
# restore it (a CHANGED folder: its chain of bases first, oldest first).
#
# After each install, record the commit: Set-Content D:\Geeg\backups\n30\installed.txt "<commit> <time>"
# (the backup folder is named after it when -Commit is not given).
#
# Not backed up (re-fetched or re-copied instead): downloaded speech models in files/models,
# and the big model folders models/ and call/ on shared storage (copies live in C:\Models).
param(
    [string]$Commit = "",
    [string]$Target = "HEAD",
    [switch]$SchemaChange,
    [switch]$Full,
    [string]$Serial = "de55e241",
    [string]$Root = "D:\Geeg\backups\n30",
    [int]$Keep = 10,
    # cfg's "Hey Geeg" voice samples (Sound Recorder files named with "geeg"). Kept here, outside the
    # rotating backups, and never in the repo.
    [string]$Voice = "D:\Geeg\voice-samples\n30",
    # Also check the backup a second time from a fresh unpack on the laptop and compare the counts.
    [switch]$RestoreTest,
    # No new backup while the newest verified one is younger than this (0 = always back up).
    [double]$MaxAgeHours = 12
)
$ErrorActionPreference = "Stop"
$adb = "C:\Android\sdk\platform-tools\adb.exe"
$py = "C:\Users\10230\AppData\Local\Python\pythoncore-3.15-64\python.exe"
$repo = Split-Path $PSScriptRoot
$events = "C:\Geeg\crash_events.log"
function Phone([string]$cmd) { & $adb -s $Serial shell $cmd }
function Su([string]$cmd) { & $adb -s $Serial shell "su -c '$cmd'" }
function Log-Event([string]$m) {
    try { $s = [IO.File]::AppendText($events); $s.WriteLine("$((Get-Date).ToString('yyyy-MM-dd HH:mm:ss')) n30-backup $m"); $s.Flush(); $s.Close() } catch { }
}

if ((& $adb -s $Serial get-state 2>$null) -ne "device") { throw "N30 $Serial is not connected" }
# The phone can't say which commit it runs (versionName stays 0.1.0), so each install writes it to
# installed.txt next to the backups: "<commit> <time>". Without -Commit the folder is named after that.
$installed = Join-Path $Root "installed.txt"
if (-not $Commit -and (Test-Path $installed)) { $Commit = ((Get-Content $installed -TotalCount 1) -split '\s+')[0] }
if (-not $Commit) { $Commit = "unknown" }

# What the tar covers. The manifest uses the same roots and leaves out the same files, plus
# last_backup.txt, which this script writes itself.
$roots = "data/data/app.geeg sdcard/Android/data/app.geeg/files"
$tarExcludes = "--exclude=data/data/app.geeg/files/models/*.onnx --exclude=data/data/app.geeg/files/models/*.onnx.data " +
               "--exclude=data/data/app.geeg/cache --exclude=data/data/app.geeg/code_cache " +
               "--exclude=sdcard/Android/data/app.geeg/files/models --exclude=sdcard/Android/data/app.geeg/files/call"
$leftOut = '^data/data/app\.geeg/files/models/.*\.onnx(\.data)?$|^data/data/app\.geeg/(cache|code_cache)/|^sdcard/Android/data/app\.geeg/files/(models|call)/|^data/data/app\.geeg/files/last_backup\.txt$'

# path -> "size mtime", read from the phone (read only).
function Read-Manifest {
    $lines = Su "cd / && find $roots -type f -exec stat -c %s^%Y^%n {} +"
    $m = [ordered]@{}
    foreach ($l in @($lines)) {
        $p = "$l".Trim() -split '\^', 3
        if ($p.Count -eq 3 -and $p[2] -notmatch $leftOut) { $m[$p[2]] = "$($p[0]) $($p[1])" }
    }
    if ($m.Count -eq 0) { throw "could not list the app's files on the phone" }
    return $m
}
function Save-Manifest($m, [string]$path) {
    $m.GetEnumerator() | Sort-Object Key | ForEach-Object { "$($_.Value)`t$($_.Key)" } | Set-Content -Encoding utf8 $path
}
function Load-Manifest([string]$path) {
    $m = @{}
    foreach ($l in Get-Content -Encoding utf8 $path) { $p = $l -split "`t", 2; if ($p.Count -eq 2) { $m[$p[1]] = $p[0] } }
    return $m
}
# Database versions in the app's code at a commit: every SQLiteOpenHelper(..., <version>) line.
function Schema-Lines([string]$rev) {
    $out = & git -C $repo grep -h -E "SQLiteOpenHelper\(" $rev -- app/src/main 2>$null
    return (@($out) | ForEach-Object { ($_ -replace '\s+', ' ').Trim() } | Sort-Object) -join "`n"
}

# When a backup was verified: the time in its VERIFIED marker, else the marker's file time.
function Backup-Time([string]$dir) {
    $v = Join-Path $dir "VERIFIED"
    if (-not (Test-Path $v)) { return $null }
    $t = [datetime]::MinValue
    if ([datetime]::TryParse(((Get-Content $v -TotalCount 1) -replace '^﻿', '').Trim(), [ref]$t)) { return $t }
    return (Get-Item $v).LastWriteTime
}

# Which case.
$newest = Get-ChildItem $Root -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending |
    Where-Object { (Test-Path (Join-Path $_.FullName "VERIFIED")) -and (Test-Path (Join-Path $_.FullName "manifest.tsv")) } |
    Select-Object -First 1
$why = ""
if ($Full) { $why = "-Full" }
elseif ($SchemaChange) { $why = "-SchemaChange" }
elseif (-not $newest) { $why = "no verified backup with a manifest" }
elseif ($Commit -eq "unknown") { $why = "installed commit unknown" }
else {
    $before = Schema-Lines $Commit; $after = Schema-Lines $Target
    if (-not $before -or -not $after) { $why = "could not read the database versions at $Commit or $Target" }
    elseif ($before -ne $after) { $why = "a database version changes between $Commit and $Target" }
}
# At most one backup every 12 hours (cfg, Dec 16 23:30Z: "No backup necessary change that rule to
# once every 12 hours"): a verified backup younger than -MaxAgeHours covers the install, unless a
# database version changes (then FULL, whatever its age) or -Full / -SchemaChange is given.
if (-not $why -and $newest -and $MaxAgeHours -gt 0) {
    $at = Backup-Time $newest.FullName
    if ($at) {
        $age = ((Get-Date) - $at).TotalHours
        if ($age -lt $MaxAgeHours) {
            $msg = "SKIP: $($newest.Name) is {0:N1} h old (under $MaxAgeHours h); it covers the install of $Target" -f $age
            Log-Event $msg; Write-Output $msg
            Write-Output "Backup: $($newest.FullName)"
            Write-Output "CHECK OK (within $MaxAgeHours h)"
            exit 0
        }
    }
}
$now = Read-Manifest
$case = "FULL"
$changed = @(); $gone = @()
if (-not $why) {
    $base = Load-Manifest (Join-Path $newest.FullName "manifest.tsv")
    $changed = @($now.Keys | Where-Object { $base[$_] -ne $now[$_] })
    $gone = @($base.Keys | Where-Object { -not $now.Contains($_) })
    $case = if ($changed.Count -eq 0 -and $gone.Count -eq 0) { "REUSE" } else { "CHANGED" }
}

if ($case -eq "REUSE") {
    $msg = "REUSE: no change since $($newest.Name) ($($now.Count) files); it covers the install of $Target"
    Log-Event $msg; Write-Output $msg
    Write-Output "Backup: $($newest.FullName)"
    Write-Output "CHECK OK (reused)"
    exit 0
}

$stamp = Get-Date -Format "yyyy-MM-dd_HHmm"
$dir = Join-Path $Root ("${stamp}_$Commit" + $(if ($case -eq "CHANGED") { "_changed" } else { "" }))
New-Item -ItemType Directory -Force $dir | Out-Null

# 1. The files, as one tar: everything (FULL) or only the changed ones (CHANGED).
$tmp = "/data/local/tmp/geeg-backup.tar"
if ($case -eq "FULL") {
    Su "cd / && tar -cf $tmp $roots $tarExcludes && chmod 644 $tmp"
} else {
    $list = Join-Path $env:TEMP "geeg-changed.list"
    [IO.File]::WriteAllText($list, (($changed | Sort-Object) -join "`n") + "`n")
    & $adb -s $Serial push $list /data/local/tmp/geeg-changed.list | Out-Null
    Remove-Item $list
    Su "cd / && tar -cf $tmp -T /data/local/tmp/geeg-changed.list && chmod 644 $tmp && rm -f /data/local/tmp/geeg-changed.list"
    Set-Content -Encoding utf8 (Join-Path $dir "BASE.txt") $newest.Name
    ($gone | Sort-Object) | Set-Content -Encoding utf8 (Join-Path $dir "DELETED.txt")
}
& $adb -s $Serial pull $tmp (Join-Path $dir "app-data.tar") | Out-Null
Su "rm -f $tmp"
if (-not (Test-Path (Join-Path $dir "app-data.tar"))) { throw "tar was not pulled" }
Save-Manifest $now (Join-Path $dir "manifest.tsv")

# 2. The installed APK, unless the backup this one builds on already holds the same file (APK.txt then
# names the folder that has it).
$apkPath = (((Phone "pm path app.geeg") -split "`n" | Where-Object { $_ -match "base.apk" } | Select-Object -First 1) -replace "^package:", "").Trim()
$apkSha = ("$(Su "sha256sum $apkPath")" -split '\s+')[0]
$apkHome = Split-Path $dir -Leaf
if ($case -eq "CHANGED") {
    $baseSha = Join-Path $newest.FullName "app-debug.apk.sha256"
    if ($apkSha -and (Test-Path $baseSha) -and ((Get-Content $baseSha -TotalCount 1).Trim() -eq $apkSha)) {
        $bt = Join-Path $newest.FullName "APK.txt"
        $apkHome = if (Test-Path $bt) { (Get-Content $bt -TotalCount 1).Trim() } else { $newest.Name }
    }
}
if ($apkHome -eq (Split-Path $dir -Leaf)) { & $adb -s $Serial pull $apkPath (Join-Path $dir "app-debug.apk") | Out-Null }
else { Set-Content -Encoding utf8 (Join-Path $dir "APK.txt") $apkHome }
if ($apkSha) { Set-Content -Encoding utf8 (Join-Path $dir "app-debug.apk.sha256") $apkSha }

# 3. Facts about the install, and the check (a CHANGED backup is checked as its whole chain).
$ver = (Phone "dumpsys package app.geeg") | Select-String "versionName|versionCode|lastUpdateTime" | ForEach-Object { $_.Line.Trim() }
$models = Su "ls -l /sdcard/Android/data/app.geeg/files/models /sdcard/Android/data/app.geeg/files/call /data/data/app.geeg/files/models 2>/dev/null"
$owner = Su "stat -c %u:%g /data/data/app.geeg"
$check = & $py -I (Join-Path $PSScriptRoot "n30-backup-check.py") $dir
$checkOk = $LASTEXITCODE -eq 0
$sizeMb = [math]::Round(((Get-ChildItem $dir | Measure-Object Length -Sum).Sum) / 1MB, 1)
$chain = @()
$cur = $dir
while (Test-Path (Join-Path $cur "BASE.txt")) { $b = (Get-Content (Join-Path $cur "BASE.txt") -TotalCount 1).Trim(); $chain = ,$b + $chain; $cur = Join-Path $Root $b }

@"
Geeg N30 backup ($case$(if ($why) { ": $why" }))
Date: $(Get-Date -Format "yyyy-MM-dd HH:mm:ss zzz")
Phone: $Serial
Installed commit: $Commit
About to install: $Target
$(if ($case -eq "CHANGED") { "Builds on: $($chain -join ' -> ') ($($changed.Count) files changed or new, $($gone.Count) gone)" })
$($ver -join "`n")
Data owner uid:gid on the phone: $owner
Backup size: $sizeMb MB

Check$(if ($case -eq "CHANGED") { " (the whole chain unpacked in order)" }):
$($check -join "`n")

Not in this backup: values encrypted with the Android Keystore (API keys, the laptop phone
token) cannot be restored from a backup; re-enter the keys and re-link the laptop after a restore.
Downloaded speech models (files/models/*.onnx) and the models/ and call/ folders on shared storage
are left out; they are re-downloaded or re-copied from C:\Models.

Model files on the phone:
$($models -join "`n")
"@ | Set-Content -Encoding utf8 (Join-Path $dir "BACKUP.txt")

$unpack = "  adb -s $Serial push app-data.tar /data/local/tmp/`n  adb -s $Serial shell `"su -c 'cd / && tar -xf /data/local/tmp/app-data.tar && rm /data/local/tmp/app-data.tar'`""
$order = (@($chain) + (Split-Path $dir -Leaf) | ForEach-Object { "     $Root\$_" }) -join "`n"
$steps = if ($case -eq "FULL") { "3. Copy and unpack the data (from this folder):`n$unpack" } else {
    "3. Unpack each folder's app-data.tar in this order, oldest first, then this one:`n$order`n" +
    "   For each folder, from inside it:`n$unpack`n" +
    "   After each folder that has a DELETED.txt, delete the files it lists (paths are from /):`n" +
    "  adb -s $Serial shell `"su -c 'cd / && rm -f <path>'`"   (one per line of DELETED.txt)"
}
@"
Restoring this backup to the N30 (phone $Serial, rooted)$(if ($case -eq "CHANGED") { ". This folder holds only the files that changed since $($newest.Name); its bases are needed too." })

1. Install the saved app:      adb -s $Serial install -r app-debug.apk   (the APK in $(if ($apkHome -eq (Split-Path $dir -Leaf)) { "this folder" } else { "$Root\$apkHome" }))
2. Stop it:                    adb -s $Serial shell am force-stop app.geeg
$steps
4. Give it back to the app (check the owner first: stat -c %u:%g /data/data/app.geeg; it was $owner):
                               adb -s $Serial shell "su -c 'chown -R ${owner} /data/data/app.geeg && restorecon -R /data/data/app.geeg'"
5. Re-copy models if they are missing (from C:\Models), re-enter API keys, re-link the laptop.
"@ | Set-Content -Encoding utf8 (Join-Path $dir "RESTORE.txt")

Write-Output "$case backup$(if ($why) { " ($why)" }): $dir ($sizeMb MB$(if ($case -eq 'CHANGED') { ", $($changed.Count) changed, $($gone.Count) gone, base $($newest.Name)" }))"
$check | Write-Output
if (-not $checkOk) { Log-Event "$case backup FAILED its check: $dir"; throw "backup check failed" }
Set-Content -Encoding utf8 (Join-Path $dir "VERIFIED") (Get-Date -Format s)
Log-Event "$case backup verified: $(Split-Path $dir -Leaf) ($sizeMb MB)$(if ($why) { " - $why" })"

# 4. Tell the phone when it was last backed up (Geeg's Diagnostics tab reads it).
$ms = [DateTimeOffset]::Now.ToUnixTimeMilliseconds()
Su "echo $ms > /data/data/app.geeg/files/last_backup.txt && chown ${owner} /data/data/app.geeg/files/last_backup.txt && chmod 600 /data/data/app.geeg/files/last_backup.txt && restorecon /data/data/app.geeg/files/last_backup.txt 2>/dev/null" | Out-Null

# 5. Optional: check again from a fresh unpack on the laptop (not the phone) and compare the counts.
if ($RestoreTest) {
    $again = & $py -I (Join-Path $PSScriptRoot "n30-backup-check.py") $dir
    $same = ($LASTEXITCODE -eq 0) -and ((Compare-Object ($check | Where-Object { $_ -notmatch "^tar entries" }) ($again | Where-Object { $_ -notmatch "^tar entries" })) -eq $null)
    "Restore test (fresh copy on the laptop): " + $(if ($same) { "OK, same counts" } else { "DIFFERENT" }) | Tee-Object -Append (Join-Path $dir "BACKUP.txt")
    if (-not $same) { throw "restore test failed" }
}

# 6. Keep the newest $Keep backups, and every base a kept backup still builds on.
$all = @(Get-ChildItem $Root -Directory | Sort-Object Name -Descending)
$keepNames = @{}
foreach ($d in ($all | Select-Object -First $Keep)) {
    $c = $d.FullName
    while ($c) {
        $keepNames[(Split-Path $c -Leaf)] = $true
        $bf = Join-Path $c "BASE.txt"
        $c = if (Test-Path $bf) { Join-Path $Root ((Get-Content $bf -TotalCount 1).Trim()) } else { $null }
    }
}
$all | Where-Object { -not $keepNames.ContainsKey($_.Name) } | Remove-Item -Recurse -Force

# 7. cfg's wake-word samples: copy any new Sound Recorder file named with "geeg" (the phone keeps its copy).
New-Item -ItemType Directory -Force $Voice | Out-Null
$samples = Phone "find /sdcard/Music/Recordings -type f -iname '*geeg*' 2>/dev/null"
foreach ($s in @($samples | Where-Object { $_ -and $_.Trim() })) {
    $s = $s.Trim()
    $dest = Join-Path $Voice ([IO.Path]::GetFileName($s))
    if (-not (Test-Path $dest)) { & $adb -s $Serial pull $s $dest | Out-Null; Write-Output "Voice sample copied: $dest" }
}

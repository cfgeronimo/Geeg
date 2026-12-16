# Backs up Geeg's data from the OnePlus N30 (serial de55e241) to D:\Geeg\backups\n30\.
# Run it before every install. Read-only on the phone except a temporary tar in /data/local/tmp,
# which it deletes. Keeps the newest 10 backups. Holds no secrets.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\n30-backup.ps1 [-Commit <installed commit>] [-RestoreTest]
# After each install, record the commit: Set-Content D:\Geeg\backups\n30\installed.txt "<commit> <time>"
# (the backup folder is named after it when -Commit is not given).
# After a checked backup it writes the time (epoch ms) to files/last_backup.txt on the phone.
#
# Not backed up (re-fetched or re-copied instead): downloaded speech models in files/models,
# and the big model folders models/ and call/ on shared storage (copies live in C:\Models).
param(
    [string]$Commit = "",
    [string]$Serial = "de55e241",
    [string]$Root = "D:\Geeg\backups\n30",
    [int]$Keep = 10,
    # cfg's "Hey Geeg" voice samples (Sound Recorder files named with "geeg"). Kept here, outside the
    # rotating backups, and never in the repo.
    [string]$Voice = "D:\Geeg\voice-samples\n30",
    # Also unpack the backup into a fresh temp folder on the laptop and check the counts match.
    [switch]$RestoreTest
)
$ErrorActionPreference = "Stop"
$adb = "C:\Android\sdk\platform-tools\adb.exe"
$py = "C:\Users\10230\AppData\Local\Python\pythoncore-3.15-64\python.exe"
function Phone([string]$cmd) { & $adb -s $Serial shell $cmd }
function Su([string]$cmd) { & $adb -s $Serial shell "su -c '$cmd'" }

if ((& $adb -s $Serial get-state 2>$null) -ne "device") { throw "N30 $Serial is not connected" }
# The phone can't say which commit it runs (versionName stays 0.1.0), so each install writes it to
# installed.txt next to the backups: "<commit> <time>". Without -Commit the folder is named after that.
$installed = Join-Path $Root "installed.txt"
if (-not $Commit -and (Test-Path $installed)) { $Commit = ((Get-Content $installed -TotalCount 1) -split '\s+')[0] }
if (-not $Commit) { $Commit = "unknown" }
$stamp = Get-Date -Format "yyyy-MM-dd_HHmm"
$dir = Join-Path $Root "${stamp}_$Commit"
New-Item -ItemType Directory -Force $dir | Out-Null

# 1. Private data and the app's shared-storage files (without the model folders), as one tar.
$tmp = "/data/local/tmp/geeg-backup.tar"
$parts = "data/data/app.geeg --exclude=data/data/app.geeg/files/models/*.onnx --exclude=data/data/app.geeg/files/models/*.onnx.data " +
         "--exclude=data/data/app.geeg/cache --exclude=data/data/app.geeg/code_cache " +
         "sdcard/Android/data/app.geeg/files --exclude=sdcard/Android/data/app.geeg/files/models --exclude=sdcard/Android/data/app.geeg/files/call"
Su "cd / && tar -cf $tmp $parts && chmod 644 $tmp"
& $adb -s $Serial pull $tmp (Join-Path $dir "app-data.tar") | Out-Null
Su "rm -f $tmp"
if (-not (Test-Path (Join-Path $dir "app-data.tar"))) { throw "tar was not pulled" }

# 2. The installed APK.
$apkPath = ((Phone "pm path app.geeg") -split "`n" | Where-Object { $_ -match "base.apk" } | Select-Object -First 1) -replace "^package:", ""
& $adb -s $Serial pull $apkPath.Trim() (Join-Path $dir "app-debug.apk") | Out-Null

# 3. Facts about the install.
$ver = (Phone "dumpsys package app.geeg") | Select-String "versionName|versionCode|lastUpdateTime" | ForEach-Object { $_.Line.Trim() }
$models = Su "ls -l /sdcard/Android/data/app.geeg/files/models /sdcard/Android/data/app.geeg/files/call /data/data/app.geeg/files/models 2>/dev/null"
$owner = Su "stat -c %u:%g /data/data/app.geeg"
$check = & $py -I (Join-Path $PSScriptRoot "n30-backup-check.py") $dir
$checkOk = $LASTEXITCODE -eq 0
$sizeMb = [math]::Round(((Get-ChildItem $dir | Measure-Object Length -Sum).Sum) / 1MB, 1)

@"
Geeg N30 backup
Date: $(Get-Date -Format "yyyy-MM-dd HH:mm:ss zzz")
Phone: $Serial
Installed commit: $Commit
$($ver -join "`n")
Data owner uid:gid on the phone: $owner
Backup size: $sizeMb MB

Check:
$($check -join "`n")

Not in this backup: values encrypted with the Android Keystore (API keys, the laptop phone
token) cannot be restored from a backup; re-enter the keys and re-link the laptop after a restore.
Downloaded speech models (files/models/*.onnx) and the models/ and call/ folders on shared storage
are left out; they are re-downloaded or re-copied from C:\Models.

Model files on the phone:
$($models -join "`n")
"@ | Set-Content -Encoding utf8 (Join-Path $dir "BACKUP.txt")

@"
Restoring this backup to the N30 (phone $Serial, rooted)

1. Install the saved app:      adb -s $Serial install -r app-debug.apk
2. Stop it:                    adb -s $Serial shell am force-stop app.geeg
3. Copy and unpack the data:   adb -s $Serial push app-data.tar /data/local/tmp/
                               adb -s $Serial shell "su -c 'cd / && tar -xf /data/local/tmp/app-data.tar && rm /data/local/tmp/app-data.tar'"
4. Give it back to the app (check the owner first: stat -c %u:%g /data/data/app.geeg; it was $owner):
                               adb -s $Serial shell "su -c 'chown -R ${owner} /data/data/app.geeg && restorecon -R /data/data/app.geeg'"
5. Re-copy models if they are missing (from C:\Models), re-enter API keys, re-link the laptop.
"@ | Set-Content -Encoding utf8 (Join-Path $dir "RESTORE.txt")

Write-Output "Backup: $dir ($sizeMb MB)"
$check | Write-Output
if (-not $checkOk) { throw "backup check failed" }

# 4. Tell the phone when it was last backed up (Geeg's Diagnostics tab reads it).
$ms = [DateTimeOffset]::Now.ToUnixTimeMilliseconds()
Su "echo $ms > /data/data/app.geeg/files/last_backup.txt && chown ${owner} /data/data/app.geeg/files/last_backup.txt && chmod 600 /data/data/app.geeg/files/last_backup.txt && restorecon /data/data/app.geeg/files/last_backup.txt 2>/dev/null" | Out-Null

# 5. Optional: restore onto a copy on the laptop (not the phone) and compare the counts.
if ($RestoreTest) {
    $again = & $py -I (Join-Path $PSScriptRoot "n30-backup-check.py") $dir
    $same = ($LASTEXITCODE -eq 0) -and ((Compare-Object ($check | Where-Object { $_ -notmatch "^tar entries" }) ($again | Where-Object { $_ -notmatch "^tar entries" })) -eq $null)
    "Restore test (fresh copy on the laptop): " + $(if ($same) { "OK, same counts" } else { "DIFFERENT" }) | Tee-Object -Append (Join-Path $dir "BACKUP.txt")
    if (-not $same) { throw "restore test failed" }
}

# 6. Keep the newest $Keep backups.
Get-ChildItem $Root -Directory | Sort-Object Name -Descending | Select-Object -Skip $Keep | Remove-Item -Recurse -Force

# 7. cfg's wake-word samples: copy any new Sound Recorder file named with "geeg" (the phone keeps its copy).
New-Item -ItemType Directory -Force $Voice | Out-Null
$samples = Phone "find /sdcard/Music/Recordings -type f -iname '*geeg*' 2>/dev/null"
foreach ($s in @($samples | Where-Object { $_ -and $_.Trim() })) {
    $s = $s.Trim()
    $dest = Join-Path $Voice ([IO.Path]::GetFileName($s))
    if (-not (Test-Path $dest)) { & $adb -s $Serial pull $s $dest | Out-Null; Write-Output "Voice sample copied: $dest" }
}

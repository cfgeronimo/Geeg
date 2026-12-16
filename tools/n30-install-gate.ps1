# Finish plan step 8: the live N30 gets a build only when the worker-phone test farm passed for
# that exact commit and a verified backup is under 12 hours old. Run tools/n30-backup.ps1 first
# (it skips when the newest backup is under 12 hours old), then this, then the install; exit 0 means go.
#   powershell -NoProfile -File tools\n30-install-gate.ps1 [-Commit <full sha>] [-FarmApk <path to app-farm.apk>]
param(
    [string]$Commit = (git rev-parse HEAD).Trim(),
    [string]$FarmApk = "app\build\outputs\apk\farm\app-farm.apk",
    [string]$Reports = "C:\Geeg\farm\reports",
    [string]$Backups = "D:\Geeg\backups\n30",
    [double]$MaxBackupHours = 12
)
$ErrorActionPreference = "Stop"
$file = Join-Path $Reports "$Commit.json"
if (-not (Test-Path $file)) { Write-Output "GATE CLOSED: no farm report for $Commit (not tested)"; exit 1 }
$report = Get-Content $file -Raw | ConvertFrom-Json
if ($report.commit -ne $Commit) { Write-Output "GATE CLOSED: the report is for $($report.commit)"; exit 1 }
# The runner writes the report, replays the regression cases, then writes it again. An error or a
# power cut in between leaves a green file that never saw the replay, so only a report the runner
# marked as finished ("final": true, written as its very last step) counts.
if ($report.final -ne $true) { Write-Output "GATE CLOSED: the farm report is not marked final (the run did not finish, or the runner is older than the final field)"; exit 1 }
if ($report.green -ne $true) {
    $red = @($report.shards | Where-Object { -not $_.green } | ForEach-Object { "shard $($_.index) on $($_.device): $($_.failed -join ', ') $($_.reason)" })
    Write-Output "GATE CLOSED: the farm run was not all green"; $red | ForEach-Object { Write-Output "  $_" }; exit 1
}
# A run with no Android tests proves nothing about the app: there must be an android shard, and
# the android shards together must have run at least one test (shards can be moved or rerun, so
# the sum is what counts).
$android = @($report.shards | Where-Object { $_.kind -eq "android" })
if ($android.Count -eq 0) { Write-Output "GATE CLOSED: the report has no android shard"; exit 1 }
$ran = ($android | Measure-Object -Property tests -Sum).Sum
if (-not $ran -or $ran -le 0) { Write-Output "GATE CLOSED: the android shards ran 0 tests"; exit 1 }
# A test whose process died once and passed when rerun alone leaves the report green, but the live
# N30 does not get a build on that alone.
$crashed = @($report.crashed) + @($report.shards | ForEach-Object { $_.crashed }) | Where-Object { $_ }
# Plan rule (Dec 16): that is fine only when the same test also passed on a second phone in this
# run or in the previous green run, and never after two runs in a row with a crash. The farm works
# that out and writes it as "install_ok" (true/false); without that field a crash keeps the gate shut.
if ($crashed.Count -gt 0 -and $report.install_ok -ne $true) {
    Write-Output "GATE CLOSED: a test process died during this run ($($crashed -join ', ')) and the report does not clear it (install_ok is not true)"; exit 1
}
if ($null -ne $report.install_ok -and $report.install_ok -ne $true) {
    Write-Output "GATE CLOSED: the farm's verdict says no install (install_ok is false)"; exit 1
}
# The farm tests the farm APK (app.geeg.test) built from this commit, not the live APK. Its hash
# must be in the report and equal to the farm APK built here.
if (-not $report.apk_sha256.app) { Write-Output "GATE CLOSED: the report names no app APK hash"; exit 1 }
if (-not (Test-Path $FarmApk)) { Write-Output "GATE CLOSED: no farm APK at $FarmApk to compare with the report"; exit 1 }
$hash = (Get-FileHash $FarmApk -Algorithm SHA256).Hash.ToLower()
if ($report.apk_sha256.app.ToLower() -ne $hash) {
    Write-Output "GATE CLOSED: the farm tested a different farm APK than the one built here"; exit 1
}
# Backup (cfg, Dec 16 23:30Z: back up at most once every 12 hours): any verified backup in
# $Backups younger than $MaxBackupHours counts, and the gate names the one it used. When a database
# version changes between the installed commit (installed.txt) and $Commit, the backup must also
# be newer than that install, so the data from just before the migration is saved.
function Backup-Time([string]$dir) {
    $v = Join-Path $dir "VERIFIED"
    $t = [datetime]::MinValue
    if ([datetime]::TryParse(((Get-Content $v -TotalCount 1) -replace '^﻿', '').Trim(), [ref]$t)) { return $t }
    return (Get-Item $v).LastWriteTime
}
function Schema-Lines([string]$rev) {
    $out = & git -C (Split-Path $PSScriptRoot) grep -h -E "SQLiteOpenHelper\(" $rev -- app/src/main 2>$null
    return (@($out) | ForEach-Object { ($_ -replace '\s+', ' ').Trim() } | Sort-Object) -join "`n"
}
$verified = @(Get-ChildItem $Backups -Directory -ErrorAction SilentlyContinue |
    Where-Object { Test-Path (Join-Path $_.FullName "VERIFIED") } |
    ForEach-Object { [pscustomobject]@{ Name = $_.Name; At = (Backup-Time $_.FullName) } } |
    Sort-Object At -Descending)
if ($verified.Count -eq 0) { Write-Output "GATE CLOSED: no verified backup in $Backups; run tools\n30-backup.ps1 -Target $Commit"; exit 1 }
$latest = $verified[0]
$age = ((Get-Date) - $latest.At).TotalHours
if ($age -ge $MaxBackupHours) {
    Write-Output ("GATE CLOSED: the newest verified backup ($($latest.Name)) is {0:N1} h old (limit $MaxBackupHours h); run tools\n30-backup.ps1 -Target $Commit" -f $age); exit 1
}
$installedFile = Join-Path $Backups "installed.txt"
if (Test-Path $installedFile) {
    $parts = (Get-Content $installedFile -TotalCount 1) -split '\s+'
    $before = Schema-Lines $parts[0]; $after = Schema-Lines $Commit
    $installedAt = [datetime]::MinValue
    if (-not $before -or -not $after) { Write-Output "GATE CLOSED: could not read the database versions at $($parts[0]) or $Commit"; exit 1 }
    if ($before -ne $after) {
        if ($parts.Count -lt 2 -or -not [datetime]::TryParse($parts[1], [ref]$installedAt) -or $latest.At -le $installedAt) {
            Write-Output "GATE CLOSED: a database version changes between $($parts[0]) and $Commit, and no verified backup was taken since that install; run tools\n30-backup.ps1 -Target $Commit"; exit 1
        }
    }
}
Write-Output ("Backup used: $($latest.Name), verified $($latest.At.ToString('s')), {0:N1} h old" -f $age)
Write-Output "GATE OPEN: farm green for $Commit ($(@($report.shards).Count) shards, $ran android tests)"
exit 0

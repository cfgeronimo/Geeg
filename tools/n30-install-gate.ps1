# Finish plan step 8: the live N30 gets a build only when the worker-phone test farm passed for
# that exact commit. Run before tools/n30-backup.ps1 and the install; exit code 0 means go.
#   powershell -NoProfile -File tools\n30-install-gate.ps1 [-Commit <full sha>] [-FarmApk <path to app-farm.apk>]
param(
    [string]$Commit = (git rev-parse HEAD).Trim(),
    [string]$FarmApk = "app\build\outputs\apk\farm\app-farm.apk",
    [string]$Reports = "C:\Geeg\farm\reports"
)
$ErrorActionPreference = "Stop"
$file = Join-Path $Reports "$Commit.json"
if (-not (Test-Path $file)) { Write-Output "GATE CLOSED: no farm report for $Commit (not tested)"; exit 1 }
$report = Get-Content $file -Raw | ConvertFrom-Json
if ($report.commit -ne $Commit) { Write-Output "GATE CLOSED: the report is for $($report.commit)"; exit 1 }
if ($report.green -ne $true) {
    $red = @($report.shards | Where-Object { -not $_.green } | ForEach-Object { "shard $($_.index) on $($_.device): $($_.failed -join ', ') $($_.reason)" })
    Write-Output "GATE CLOSED: the farm run was not all green"; $red | ForEach-Object { Write-Output "  $_" }; exit 1
}
# The farm tests the farm APK (app.geeg.test) built from this commit, not the live APK.
if (Test-Path $FarmApk) {
    $hash = (Get-FileHash $FarmApk -Algorithm SHA256).Hash.ToLower()
    if ($report.apk_sha256.app -and $report.apk_sha256.app.ToLower() -ne $hash) {
        Write-Output "GATE CLOSED: the farm tested a different farm APK than the one built here"; exit 1
    }
}
Write-Output "GATE OPEN: farm green for $Commit ($(@($report.shards).Count) shards)"
exit 0

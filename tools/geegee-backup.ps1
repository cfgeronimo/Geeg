# Copies Geegee's own data on the N30 to the laptop before an install: the thread, the jobs, its
# memory, its settings, and its keys and links (those stay encrypted with a key that never leaves the
# phone, so a copy of them opens nothing anywhere else). Not the model and speech files: 3.9 GB that
# tools\geegee-install.ps1 copies from Geeg's own. Needs root on the phone; changes nothing there.
#
#   tools\geegee-backup.ps1 [-Target <what is about to be installed>] [-Serial de55e241]
#
# The copy lands in D:\Geeg\backups\n30\geegee_<date>_<time>_<target>\ as geegee-data.tgz with a
# listing beside it, and is opened once to check it. Exit code 0 only when that worked.
param(
    [string]$Target = 'manual',
    [string]$Serial = 'de55e241',
    [string]$Package = 'app.geegee',
    [string]$Root = 'D:\Geeg\backups\n30'
)
$ErrorActionPreference = 'Continue'
if ($Target -notmatch '^[A-Za-z0-9._-]+$') { throw 'target: letters, digits, dot, - and _ only' }
$adb = 'C:\Android\sdk\platform-tools\adb.exe'
function Step([string]$text) { Write-Output ("[backup {0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $text) }

$devices = (& $adb devices | Out-String)
if ($devices -notmatch "(?m)^$([regex]::Escape($Serial))\s+device") { Write-Output "The N30 ($Serial) is not on the cable."; exit 2 }
$dir = Join-Path $Root ("geegee_{0}_{1}" -f (Get-Date -Format 'yyyy-MM-dd_HHmm'), $Target)
New-Item -ItemType Directory -Force $dir | Out-Null
$onPhone = '/data/local/tmp/geegee-data.tgz'
# Everything of its own but what the install script puts back (models) and what Android rebuilds (caches).
& $adb -s $Serial shell "su -c 'cd /data/data/$Package && tar czf $onPhone --exclude=./files/models --exclude=./cache --exclude=./code_cache . && chmod 644 $onPhone'" | Out-Null
$size = (& $adb -s $Serial shell "ls -l $onPhone 2>/dev/null" | Out-String).Trim()
if (-not $size) { Write-Output 'The copy could not be made on the phone (is it rooted, is the app installed?).'; exit 1 }
& $adb -s $Serial pull $onPhone (Join-Path $dir 'geegee-data.tgz') | Out-Null
& $adb -s $Serial shell "rm -f $onPhone" | Out-Null
$file = Join-Path $dir 'geegee-data.tgz'
if (-not (Test-Path $file) -or (Get-Item $file).Length -lt 200) { Write-Output 'The copy did not arrive on the laptop.'; exit 1 }
# Opened once: a copy that cannot be read is not a backup.
$listing = (& tar -tzf $file 2>$null)
if ($LASTEXITCODE -ne 0 -or -not $listing) { Write-Output "The copy at $file cannot be opened."; exit 1 }
$listing | Set-Content -Encoding utf8 (Join-Path $dir 'listing.txt')
$must = @('conversation.jsonl', 'shared_prefs', 'databases') | Where-Object { -not ($listing -match [regex]::Escape($_)) }
if ($must) { Write-Output "The copy has no $($must -join ', '): not trusted."; exit 1 }
Step ("{0} files, {1:N0} bytes, in {2}" -f @($listing).Count, (Get-Item $file).Length, $dir)
exit 0

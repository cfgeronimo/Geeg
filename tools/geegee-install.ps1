# Puts the Geegee build (package app.geegee) on the N30 beside Geeg and makes it ready to use:
#   1. installs the APK (it has its own package, so app.geeg and its data are not touched) and grants
#      it the microphone and notifications through root (the N30 does not let adb grant them);
#   2. copies the speech files and the phone's model from Geeg's folders into Geegee's own (on the
#      phone, with root; Geeg's files are only read);
#   3. gives it the same voice and hearing choice as Geeg (shared_prefs/geeg_call.xml);
#   4. saves the link to the Geeg Laptop app with the phone token from C:\Geeg\laptop.json. The token
#      goes straight from that file to the phone and is never printed. Geegee stands on its own:
#      the link is only used once cfg switches "Laptop hand-off" on in its Settings.
# An update (the app is already there) needs only: -SkipFiles -SkipLink.
# Build first: gradlew :app:assembleGeegee.
#   powershell -NoProfile -File tools\geegee-install.ps1 [-Serial de55e241] [-LaptopUrl http://192.168.1.30:8770]
#       [-SkipFiles] [-SkipLink] [-NoGrant] [-NoStart] [-Remember facts.txt]
param(
    [string]$Serial = "de55e241",
    [string]$Apk = "app\build\outputs\apk\geegee\app-geegee.apk",
    [string]$LaptopUrl = "",
    [string]$LaptopConf = "C:\Geeg\laptop.json",
    [string]$PhoneModelFile = "Huihui-gemma-4-E2B-it-abliterated.i1-Q4_0.gguf",
    [switch]$SkipFiles,
    [switch]$SkipLink,
    # A text file of facts for Geegee's memory, one per line: "+ a fact to keep", "- the exact text of one to retire".
    # The app reads it once at its next start and deletes it (app.geeg.agent.RememberFile).
    [string]$Remember = "",
    # Without -NoGrant the runtime permissions (microphone, notifications and the rest) are granted at install.
    [switch]$NoGrant,
    [switch]$NoStart
)
# Continue, not Stop: Windows PowerShell 5.1 can turn a stderr line of adb into a fatal error under Stop.
# Each step's result is checked below instead.
$ErrorActionPreference = "Continue"
$adb = "C:\Android\sdk\platform-tools\adb.exe"
$pkg = "app.geegee"
$main = "$pkg/app.geeg.MainActivity"

function Adb { & $adb -s $Serial @args }
function Step([string]$text) { Write-Output ("[geegee {0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $text) }

if (-not (Test-Path $Apk)) { Write-Output "No APK at $Apk. Build it first: gradlew :app:assembleGeegee"; exit 1 }
$model = (Adb shell getprop ro.product.model | Out-String).Trim()
if ($model -ne "CPH2513") { Write-Output "Device $Serial is '$model', not the N30 (CPH2513). Nothing installed."; exit 1 }

Step "installing $Apk"
$out = (Adb install -r $Apk | Out-String).Trim()
Write-Output $out
if ($out -notmatch "Success") { exit 1 }
if (-not $NoGrant) {
    # The N30 does not let adb grant permissions; root does. Only the two Geegee needs to talk and to tell
    # cfg about a finished job. The rest it asks root for itself, once cfg allows it root in Magisk.
    # Contacts: so "call Alex" works and so nothing that names someone cfg knows goes to a free model service.
    foreach ($p in "android.permission.RECORD_AUDIO", "android.permission.POST_NOTIFICATIONS", "android.permission.READ_CONTACTS") {
        Adb shell "su -c 'pm grant $pkg $p'" | Out-Null
    }
    Step "microphone, notifications and contacts granted"
    # Geegee's accessibility service: with it Android lets Geegee open another app while it is not on screen
    # itself (a call goes on behind YouTube), and it is how the screen tools tap and type. The N30 does not let
    # adb change this setting, root does. Geeg's own service stays in the list.
    $service = "$pkg/app.geeg.tools.GeegAccessibility"
    $now = (Adb shell "settings get secure enabled_accessibility_services" | Out-String).Trim()
    if ($now -notmatch [regex]::Escape($service)) {
        $list = if ($now -and $now -ne "null") { "${now}:$service" } else { $service }
        Adb shell "su -c 'settings put secure enabled_accessibility_services $list; settings put secure accessibility_enabled 1'" | Out-Null
        Step "screen access switched on for Geegee (Settings > Accessibility shows it)"
    }
}

$uid = ""
$listed = (Adb shell "pm list packages -U $pkg" | Out-String)
if ($listed -match "package:$([regex]::Escape($pkg))\s+uid:(\d+)") { $uid = $Matches[1] }
if (-not $uid) { Write-Output "Could not read $pkg's uid."; exit 1 }
Step "$pkg is uid $uid"

if (-not $SkipFiles) {
    # One start so the app makes its own folders with the right owner; then it is stopped for the copies.
    Adb shell "am start -n $main" | Out-Null
    Start-Sleep -Seconds 4
    Adb shell "am force-stop $pkg" | Out-Null
    Step "copying the speech files and the phone's model on the phone (about 4.3 GB, a minute or two)"
    $script = @'
set -e
ID="$1"; MODEL="$2"
SRC=/data/media/0/Android/data/app.geeg/files
DST=/data/media/0/Android/data/app.geegee/files
[ -d "$SRC/call" ] || { echo "Geeg has no speech files to copy"; exit 2; }
mkdir -p "$DST/call" "$DST/models"
cp -a "$SRC/call/." "$DST/call/"
if [ -f "$SRC/models/$MODEL" ]; then
  if [ "$(stat -c %s "$SRC/models/$MODEL")" != "$(stat -c %s "$DST/models/$MODEL" 2>/dev/null)" ]; then cp -a "$SRC/models/$MODEL" "$DST/models/"; fi
else
  echo "phone model $MODEL not found in Geeg's folder; skipped"
fi
chown -R "$ID":ext_data_rw "$DST"
# speech-android's own files (the hearing cfg picked) live in the app's private storage.
IN=/data/data/app.geeg/files/models
OUT=/data/data/app.geegee/files/models
if [ -d "$IN" ]; then
  mkdir -p "$OUT"
  cp -a "$IN/." "$OUT/"
  chown -R "$ID":"$ID" "$OUT"
  restorecon -RF "$OUT" >/dev/null 2>&1 || true
fi
# The same voice and hearing choice as Geeg.
P=/data/data/app.geeg/shared_prefs/geeg_call.xml
if [ -f "$P" ]; then
  mkdir -p /data/data/app.geegee/shared_prefs
  cp "$P" /data/data/app.geegee/shared_prefs/geeg_call.xml
  # Geegee starts on the quick voice: on the N30 (Dec 18) Piper's first sound came after 0.3 to 1 s,
  # Kokoro's after 3 to 12 s, before every reply. "Nicer voice" in Geegee's menu switches Kokoro back on.
  sed -i 's/name="kokoro_voice" value="true"/name="kokoro_voice" value="false"/' /data/data/app.geegee/shared_prefs/geeg_call.xml
  chown "$ID":"$ID" /data/data/app.geegee/shared_prefs /data/data/app.geegee/shared_prefs/geeg_call.xml
  chmod 771 /data/data/app.geegee/shared_prefs
  chmod 660 /data/data/app.geegee/shared_prefs/geeg_call.xml
  restorecon -RF /data/data/app.geegee/shared_prefs >/dev/null 2>&1 || true
fi
du -sh "$DST/call" "$DST/models" "$OUT" 2>/dev/null
echo COPIED
'@
    $local = Join-Path $env:TEMP "geegee-setup.sh"
    [IO.File]::WriteAllText($local, ($script -replace "`r`n", "`n"), (New-Object System.Text.UTF8Encoding($false)))
    Adb push $local /data/local/tmp/geegee-setup.sh | Out-Null
    $copied = (Adb shell "su -c 'sh /data/local/tmp/geegee-setup.sh $uid $PhoneModelFile'" | Out-String).Trim()
    Adb shell "rm -f /data/local/tmp/geegee-setup.sh" | Out-Null
    Remove-Item $local -Force
    Write-Output $copied
    if ($copied -notmatch "COPIED") { Write-Output "The copy did not finish."; exit 1 }
}

if (-not $SkipLink) {
    if (-not $LaptopUrl) {
        $ip = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -like '192.168.*' } | Select-Object -First 1).IPAddress
        $LaptopUrl = if ($ip) { "http://${ip}:8770" } else { "http://192.168.1.7:8770" }
    }
    if (-not (Test-Path $LaptopConf)) { Write-Output "No $LaptopConf, so the laptop link was not set. Paste the phone token in Geegee's Settings."; }
    else {
        Step "linking to the laptop app at $LaptopUrl (the token is not shown)"
        $token = (Get-Content $LaptopConf -Raw | ConvertFrom-Json).phone_token
        if (-not $token) { Write-Output "No phone_token in $LaptopConf; link not set." }
        else {
            # Written by the app's own user into its private files; the app reads it once at start and deletes it.
            $link = (@{ url = $LaptopUrl; token = $token } | ConvertTo-Json -Compress)
            $link | & $adb -s $Serial shell "run-as $pkg sh -c 'mkdir -p files && cat > files/laptop_link.json'"
            $size = (Adb shell "run-as $pkg sh -c 'wc -c < files/laptop_link.json'" | Out-String).Trim()
            Step "link file written ($size bytes)"
            $token = $null; $link = $null
        }
    }
}

if ($Remember) {
    if (-not (Test-Path $Remember)) { Write-Output "No file at $Remember; nothing handed to Geegee's memory." }
    else {
        Get-Content $Remember -Raw | & $adb -s $Serial shell "run-as $pkg sh -c 'mkdir -p files && cat > files/remember.txt'"
        $size = (Adb shell "run-as $pkg sh -c 'wc -c < files/remember.txt'" | Out-String).Trim()
        Step "facts for Geegee's memory written ($size bytes); it reads them at its next start"
    }
}

if (-not $NoStart) {
    Step "starting Geegee"
    Adb shell "am start -n $main" | Out-Null
}
Step "done"
exit 0

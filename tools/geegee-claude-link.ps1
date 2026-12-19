# Sets up Geegee's way to cfg's Claude plan and links the N30 to it. Run on the laptop, phone on the cable.
#
#   1. installs laptop\geegee\claude_plan.py as C:\Geeg\geegee\service\claude_plan.py (only when it changed);
#   2. puts "Geegee Claude plan" in the Startup folder, so the service runs hidden after every logon;
#   3. starts the service (or restarts it after an update) and waits until it answers;
#   4. hands the link to Geegee on the phone: a file in the app's own folder that the app saves
#      encrypted and deletes. The token is never printed, and never sent again after this.
#
# The service asks the Claude Code that is signed in on this laptop with the plan. It reads no API key.
#
#   tools\geegee-claude-link.ps1 [-Serial de55e241] [-NoPhone] [-Restart] [-Status] [-Remove]
#     -NoPhone   set up and start the service only
#     -Status    say how the service is and stop there
#     -Remove    stop the service and take it out of Startup (its token and log stay in C:\Geeg\geegee)
param(
    [string]$Serial = 'de55e241',
    [string]$Package = 'app.geegee',
    [switch]$NoPhone,
    [switch]$Restart,
    [switch]$Status,
    [switch]$Remove
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$source = Join-Path $repo 'laptop\geegee\claude_plan.py'
$root = 'C:\Geeg\geegee'
$service = Join-Path $root 'service\claude_plan.py'
$adb = 'C:\Android\sdk\platform-tools\adb.exe'
$shortcut = Join-Path ([Environment]::GetFolderPath('Startup')) 'Geegee Claude plan.lnk'
$pyDir = Join-Path $env:LOCALAPPDATA 'Python\pythoncore-3.15-64'
$python = Join-Path $pyDir 'python.exe'
$pythonw = Join-Path $pyDir 'pythonw.exe'
if (-not (Test-Path $python)) { $python = (Get-Command python -ErrorAction Stop).Source; $pythonw = Join-Path (Split-Path $python) 'pythonw.exe' }

function Step([string]$text) { Write-Output ("[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $text) }
# The service's own answers go to the caller as they are; they never hold the token.
function Service([string[]]$with) { & $python $service @with 2>&1 | ForEach-Object { "$_" } }
function Running { (Service @('--status') | Out-String) -notmatch 'not running' -and $LASTEXITCODE -eq 0 }

if ($Status) {
    if (-not (Test-Path $service)) { Write-Output 'The service is not installed. Run this script without -Status.'; exit 1 }
    Service @('--status'); exit $LASTEXITCODE
}

if ($Remove) {
    if (Test-Path $service) { Service @('--stop') | Out-Null; Step 'service stopped' }
    if (Test-Path $shortcut) { Remove-Item $shortcut -Confirm:$false; Step 'taken out of Startup' }
    Write-Output "In Geegee: Menu > Brain > Claude plan > Unlink. The token and the log stay in $root."
    exit 0
}

# 1. the service's own copy
New-Item -ItemType Directory -Force (Split-Path $service) | Out-Null
$changed = -not (Test-Path $service) -or ((Get-FileHash $source).Hash -ne (Get-FileHash $service).Hash)
if ($changed) { Copy-Item $source $service -Force; Step "installed the service in $(Split-Path $service)" }

# 2. Startup
$ws = New-Object -ComObject WScript.Shell
$lnk = $ws.CreateShortcut($shortcut)
$lnk.TargetPath = $pythonw
$lnk.Arguments = "`"$service`" --serve"
$lnk.WorkingDirectory = $root
$lnk.Description = "Geegee's way to the Claude plan (asks Claude Code on this laptop)"
$lnk.Save()

# 3. running
$wasRunning = Running
if ($wasRunning -and ($changed -or $Restart)) { Service @('--stop') | Out-Null; Start-Sleep -Milliseconds 800; $wasRunning = $false; Step 'stopped the old one' }
if (-not $wasRunning) {
    # Through Explorer, so it starts as it does after a logon and inherits nothing from this window
    # (which may itself be a Claude Code session).
    Start-Process explorer.exe -ArgumentList "`"$shortcut`""
    $up = $false
    foreach ($i in 1..30) { Start-Sleep -Milliseconds 500; if (Running) { $up = $true; break } }
    if (-not $up) { Write-Output "The service did not start. See $root\claude-plan.err and claude-plan.log."; exit 1 }
    Step 'service started'
} else { Step 'service already running' }
Service @('--status')

if ($NoPhone) { exit 0 }

# 4. the phone's link
$devices = (& $adb devices | Out-String)
if ($devices -notmatch "(?m)^$([regex]::Escape($Serial))\s+device") { Write-Output "The N30 ($Serial) is not on the cable, so it was not linked. Run this again with it plugged in."; exit 2 }
$installed = (& $adb -s $Serial shell "pm list packages $Package" | Out-String)
if ($installed -notmatch "package:$([regex]::Escape($Package))\b") { Write-Output "$Package is not installed on the phone."; exit 2 }
$tmp = Join-Path $root ("link-{0}.json" -f ([guid]::NewGuid().ToString('N')))
try {
    Service @('--link', $tmp) | ForEach-Object { Step $_ }
    # Piped into the app's own folder; the app saves it encrypted and deletes the file.
    Get-Content $tmp -Raw | & $adb -s $Serial shell "run-as $Package sh -c 'mkdir -p files && cat > files/claude_plan_link.json && chmod 600 files/claude_plan_link.json'"
    $size = (& $adb -s $Serial shell "run-as $Package sh -c 'wc -c < files/claude_plan_link.json'" | Out-String).Trim()
    Step "link handed to Geegee ($size bytes; the token is not shown)"
} finally {
    if (Test-Path $tmp) { Remove-Item $tmp -Force -Confirm:$false }
}
Write-Output 'Open Geegee > Menu > Brain: "Claude plan" is linked. Tap it to use it, or say "use my Claude plan as your brain".'

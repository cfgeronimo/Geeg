# Installs Geeg Laptop shortcuts for this Windows user. Nothing is copied: the shortcuts point at
# this folder, so a git pull updates the app. Run from this folder:
#   powershell -ExecutionPolicy Bypass -File install.ps1            # Start menu + desktop + start with Windows
#   powershell -ExecutionPolicy Bypass -File install.ps1 -NoAutostart
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Uninstall
param([switch]$NoAutostart, [switch]$Uninstall)

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$app = Join-Path $here "GeegLaptop.pyw"
$shell = New-Object -ComObject WScript.Shell
$places = @{
  menu    = Join-Path ([Environment]::GetFolderPath("Programs")) "Geeg Laptop.lnk"
  desktop = Join-Path ([Environment]::GetFolderPath("Desktop")) "Geeg Laptop.lnk"
  startup = Join-Path ([Environment]::GetFolderPath("Startup")) "Geeg Laptop service.lnk"
}

if ($Uninstall) {
  $places.Values | ForEach-Object { Remove-Item $_ -ErrorAction SilentlyContinue }
  Write-Host "Shortcuts removed. Data in C:\Geeg and D:\Geeg is kept."
  exit 0
}

$py = (& py -3 -c "import sys; print(sys.executable)").Trim()
if (-not $py) { Write-Error "Python 3 (py launcher) not found"; exit 1 }
$pyw = Join-Path (Split-Path $py) "pythonw.exe"
if (-not (Test-Path $pyw)) { $pyw = $py }
$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe") |
  Where-Object { Test-Path $_ } | Select-Object -First 1

function New-Link($path, $arguments, $desc) {
  $l = $shell.CreateShortcut($path)
  $l.TargetPath = $pyw
  $l.Arguments = "`"$app`" $arguments"
  $l.WorkingDirectory = $here
  $l.Description = $desc
  if ($edge) { $l.IconLocation = "$edge,0" }
  $l.Save()
}

New-Link $places.menu "" "Geeg Laptop: workers, experiments, hand-offs from the N30"
New-Link $places.desktop "" "Geeg Laptop"
if ($NoAutostart) { Remove-Item $places.startup -ErrorAction SilentlyContinue }
else { New-Link $places.startup "--server" "Starts the Geeg laptop service at sign-in" }
Write-Host "Installed. Open 'Geeg Laptop' from the Start menu or desktop."

# Installs the always-on split test loop for this Windows user as two hidden scheduled tasks. Nothing is copied:
# the tasks point at this folder, so a git pull updates the loop. Run from this folder:
#   powershell -ExecutionPolicy Bypass -File install_splitloop.ps1             # install (starts the loop now)
#   powershell -ExecutionPolicy Bypass -File install_splitloop.ps1 -NoStart    # install, start at next logon
#   powershell -ExecutionPolicy Bypass -File install_splitloop.ps1 -Uninstall
# "Geeg Split Loop": pythonw run_splitloop.pyw at logon (no console window; one copy only, port 8775).
# "Geeg Split Loop Watchdog": pythonw run_splitloop.pyw --watchdog every 5 minutes: a playing loop whose heartbeat
# is older than 3 minutes is restarted; a loop that is not running at all is started (stopped, it only reads its
# inbox). The loop starts "stopped": press play in the app, on Discord, or: py -3 -m split.autoloop play
param([switch]$NoStart, [switch]$Uninstall)

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $here "run_splitloop.pyw"
$main = "Geeg Split Loop"
$dog = "Geeg Split Loop Watchdog"

if ($Uninstall) {
  foreach ($t in @($dog, $main)) {
    if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
      Stop-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
      Unregister-ScheduledTask -TaskName $t -Confirm:$false
    }
  }
  Write-Host "Scheduled tasks removed. Data in C:\Geeg\split is kept (control.json, reports, checkpoint)."
  exit 0
}

$py = (& py -3 -c "import sys; print(sys.executable)").Trim()
if (-not $py) { Write-Error "Python 3 (py launcher) not found"; exit 1 }
$pyw = Join-Path (Split-Path $py) "pythonw.exe"
if (-not (Test-Path $pyw)) { Write-Error "pythonw.exe not found next to $py (it is needed so no console window opens)"; exit 1 }

$user = "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

# the loop itself: at logon, hidden, never stopped by a time limit, kept on battery, one copy
$act = New-ScheduledTaskAction -Execute $pyw -Argument "`"$script`"" -WorkingDirectory $here
$trig = New-ScheduledTaskTrigger -AtLogOn -User $user
$set = New-ScheduledTaskSettingsSet -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable
Register-ScheduledTask -TaskName $main -Action $act -Trigger $trig -Settings $set -Principal $principal `
  -Description "Geeg: the always-on split test loop (hidden pythonw; play/stop from the app or Discord)" -Force | Out-Null

# the watchdog: from logon, every 5 minutes, for as long as the session lasts
$dact = New-ScheduledTaskAction -Execute $pyw -Argument "`"$script`" --watchdog" -WorkingDirectory $here
# A time trigger that starts now and repeats every 5 minutes (a repetition on an AtLogOn trigger only starts at the
# next logon), plus the logon trigger so it comes back after a reboot.
$dnow = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$dlog = New-ScheduledTaskTrigger -AtLogOn -User $user
$dlog.Repetition = $dnow.Repetition
$dtrig = @($dnow, $dlog)
$dset = New-ScheduledTaskSettingsSet -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
  -ExecutionTimeLimit (New-TimeSpan -Minutes 2) -MultipleInstances IgnoreNew -StartWhenAvailable
Register-ScheduledTask -TaskName $dog -Action $dact -Trigger $dtrig -Settings $dset -Principal $principal `
  -Description "Geeg: restarts the split test loop if its heartbeat is older than 3 minutes" -Force | Out-Null

if (-not $NoStart) {
  Start-ScheduledTask -TaskName $main
  Start-ScheduledTask -TaskName $dog
}
Write-Host "Installed '$main' and '$dog' (hidden). Press play in the app or Discord, or: py -3 -m split.autoloop play"

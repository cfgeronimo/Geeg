# One Gradle job for Geegee under the laptop's one-heavy-job lock (house rule 2: every build and test
# run waits for C:\Geeg\heavy.lock). Gentle on the laptop: half the CPU threads, a 2 GB heap, two
# workers, and the Gradle daemon is stopped afterwards. The log's path is printed first.
#
#   tools\geegee-build.ps1 -What 'what this run is for'
#       [-Tasks ':app:testDebugUnitTest :app:assembleGeegee :app:lintGeegee'] [-Name full] [-TimeoutMinutes 45]
#
#   Only some tests:  -Tasks ':app:testDebugUnitTest --tests "app.geeg.agent.*"'
#   The real services from the laptop (docs/COMMANDS.md section 22):
#       $env:GEEGEE_LIVE = '1'; ... -Tasks ':app:testDebugUnitTest --tests "app.geeg.agent.CloudBrainLiveCheck"'
#   The screens drawn at the N30's size into app\build\shots:
#       $env:GEEGEE_SHOTS = '1'; ... -Tasks ':app:testDebugUnitTest --tests "app.geeg.ui.dot.DotShots"'
#
# The APK lands in app\build\outputs\apk\geegee; tools\geegee-install.ps1 -SkipFiles -SkipLink puts it on the N30.
param(
    [Parameter(Mandatory = $true)][string]$What,
    [string]$Tasks = ':app:testDebugUnitTest :app:assembleGeegee :app:lintGeegee',
    [int]$TimeoutMinutes = 45,
    [string]$Name = 'full'
)
$repo = Split-Path -Parent $PSScriptRoot
$logs = Join-Path $env:TEMP 'geegee-heavy'
New-Item -ItemType Directory -Force $logs | Out-Null
# The lock wrapper's own journal stays out of the repo it lives in.
$env:GEEG_HEAVY_JOURNAL = Join-Path $logs 'journal.jsonl'
$env:JAVA_HOME = 'C:\Android\jdk-17'
$env:GRADLE_OPTS = '-Dorg.gradle.jvmargs="-Xmx2g -Dfile.encoding=UTF-8"'
try { (Get-Process -Id $PID).ProcessorAffinity = [IntPtr]0x3F } catch { Write-Output "affinity not set: $_" }
$log = Join-Path $logs ("{0}-{1}.log" -f (Get-Date -Format 'HHmmss'), $Name)
Write-Output "LOG=$log"
& C:\Geeg-github\scripts\heavy.ps1 -What $What `
    -Command (".\gradlew.bat $Tasks --max-workers=2 -Pkotlin.compiler.execution.strategy=in-process --console=plain") `
    -WorkDir $repo -Gradle -Who 'geegee build' -TimeoutMinutes $TimeoutMinutes -Log $log

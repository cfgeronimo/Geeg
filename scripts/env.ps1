# Dot-source this file to get the Phase 2 build tools in the current PowerShell session:
#   . scripts\env.ps1
# It reads the PATH fresh from the registry, so tools installed after this session started are
# found (docs/TOOLCHAIN.md), and it points Gradle at JDK 17 and the Android SDK.

$machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
$env:PATH = (@($machinePath, $userPath) | Where-Object { $_ }) -join ';'

# The `java` on PATH is Java 8. Gradle needs 17.
if (-not $env:GEEG_KEEP_JAVA_HOME) {
    if (Test-Path 'C:\Android\jdk-17\bin\java.exe') { $env:JAVA_HOME = 'C:\Android\jdk-17' }
}
if (-not $env:ANDROID_HOME -and (Test-Path 'C:\Android\sdk')) { $env:ANDROID_HOME = 'C:\Android\sdk' }

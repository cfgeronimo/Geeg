# Tests for scripts/scan-secrets.ps1. Each case builds a throwaway git repository in the temp folder.
# The fake keys are put together at run time, so this file holds no key-shaped string itself.
# Run: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\tests\scan-secrets.tests.ps1
$ErrorActionPreference = 'Stop'
$scan = Join-Path (Split-Path -Parent $PSScriptRoot) 'scan-secrets.ps1'
$script:failed = 0
$script:ran = 0
$utf8 = New-Object System.Text.UTF8Encoding($false)

$fakeAnthropic = 'sk-' + 'ant-' + 'api03-' + ('Zx9' * 14)
$fakeOpenAi = 'sk-' + 'proj-' + ('aB3' * 14)
$fakeLegacy = 'sk-' + ('0123456789abcdef' * 2)
$fakeGroq = 'gsk' + '_' + ('Qw7' * 16)
$fakeGoogle = 'AI' + 'za' + ('Sy4' * 11) + 'ab'

function New-Repo {
    $d = Join-Path ([IO.Path]::GetTempPath()) ('geeg-scan-' + [guid]::NewGuid().ToString('N').Substring(0, 12))
    New-Item -ItemType Directory -Path $d | Out-Null
    & cmd.exe /d /c "git -C `"$d`" init -q 2>nul" | Out-Null
    $d
}
function Add-File($repo, $rel, $text) {
    $path = Join-Path $repo $rel
    $dir = Split-Path -Parent $path
    if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    [IO.File]::WriteAllText($path, $text, $utf8)
}
function Invoke-Scan($repo) {
    $out = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $scan -Root $repo | Out-String
    @{ Code = $LASTEXITCODE; Out = $out }
}
function Assert($cond, $msg) { if (-not $cond) { throw $msg } }
function Test-Case($name, [scriptblock]$body) {
    $script:ran++
    try { & $body; Write-Output "ok    $name" }
    catch { $script:failed++; Write-Output "FAIL  $name :: $($_.Exception.Message)" }
}

Test-Case 'passes a repository with nothing to hide' {
    $r = New-Repo
    Add-File $r 'docs\notes.md' "Plain words.`nNothing secret.`n"
    $s = Invoke-Scan $r
    Assert ($s.Code -eq 0) "exit code was $($s.Code): $($s.Out)"
}

Test-Case 'refuses a file holding an Anthropic-shaped key and names the file and line' {
    $r = New-Repo
    Add-File $r 'src\config.txt' "first line`nkey = $fakeAnthropic`n"
    $s = Invoke-Scan $r
    Assert ($s.Code -eq 1) "exit code was $($s.Code): $($s.Out)"
    Assert ($s.Out -match 'src[\\/]config\.txt:2') "the file and line are not named: $($s.Out)"
}

Test-Case 'never prints the key it found' {
    $r = New-Repo
    Add-File $r 'a.txt' "key = $fakeAnthropic`n"
    $s = Invoke-Scan $r
    Assert (-not $s.Out.Contains($fakeAnthropic)) 'the whole key was printed'
    Assert (-not $s.Out.Contains($fakeAnthropic.Substring(0, 20))) 'most of the key was printed'
}

Test-Case 'refuses an OpenAI project key' {
    $r = New-Repo
    Add-File $r 'a.txt' "OPENAI=$fakeOpenAi`n"
    Assert ((Invoke-Scan $r).Code -eq 1) 'not refused'
}

Test-Case 'refuses a plain sk- key of 32 characters, the DeepSeek shape' {
    $r = New-Repo
    Add-File $r 'a.txt' "x: `"$fakeLegacy`"`n"
    Assert ((Invoke-Scan $r).Code -eq 1) 'not refused'
}

Test-Case 'refuses a Groq-shaped key and a Google-shaped key' {
    $r = New-Repo
    Add-File $r 'a.txt' "g=$fakeGroq`n"
    Add-File $r 'b.txt' "k=$fakeGoogle`n"
    $s = Invoke-Scan $r
    Assert ($s.Code -eq 1) 'not refused'
    Assert ($s.Out -match 'a\.txt' -and $s.Out -match 'b\.txt') "both files should be named: $($s.Out)"
}

Test-Case 'refuses a file named like a 0.5 credential file' {
    foreach ($name in 'keys.json', 'paid_keys.json', 'admin.token', 'agent-test.token', 'laptop.json',
        'discord.json', 'webgate_tokens.json', 'worker.json', 'key.dat') {
        $r = New-Repo
        Add-File $r "conf\$name" "{}`n"
        $s = Invoke-Scan $r
        Assert ($s.Code -eq 1) "$name was not refused"
        Assert ($s.Out -match [regex]::Escape($name)) "$name was not named"
    }
}

Test-Case 'refuses anything inside a folder named geeg_workers' {
    $r = New-Repo
    Add-File $r 'geeg_workers\p1.txt' "x`n"
    Assert ((Invoke-Scan $r).Code -eq 1) 'not refused'
}

Test-Case 'does not mistake long hyphenated names for keys' {
    $r = New-Repo
    Add-File $r 'a.md' "task-envelope-with-a-very-long-descriptive-name-here`nrisk-register-of-the-whole-project-phase-two`n"
    $s = Invoke-Scan $r
    Assert ($s.Code -eq 0) "false positive: $($s.Out)"
}

Test-Case 'leaves out files that git ignores' {
    $r = New-Repo
    Add-File $r '.gitignore' "local.txt`n"
    Add-File $r 'local.txt' "key = $fakeAnthropic`n"
    $s = Invoke-Scan $r
    Assert ($s.Code -eq 0) "an ignored file was scanned: $($s.Out)"
}

Test-Case 'skips binary files' {
    $r = New-Repo
    $bytes = [byte[]](0, 1, 2, 0) + $utf8.GetBytes($fakeAnthropic)
    [IO.File]::WriteAllBytes((Join-Path $r 'image.bin'), $bytes)
    $s = Invoke-Scan $r
    Assert ($s.Code -eq 0) "a binary file was scanned: $($s.Out)"
}

Test-Case 'finds a key in a file that is staged but not committed' {
    $r = New-Repo
    Add-File $r 'staged.txt' "key = $fakeAnthropic`n"
    & cmd.exe /d /c "git -C `"$r`" add staged.txt 2>nul" | Out-Null
    Assert ((Invoke-Scan $r).Code -eq 1) 'not refused'
}

Write-Output ''
Write-Output "$($script:ran) tests, $($script:ran - $script:failed) passed, $($script:failed) failed"
if ($script:failed -gt 0) { exit 1 }
exit 0

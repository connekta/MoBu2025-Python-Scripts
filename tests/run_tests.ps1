# Runs the UE Bridge tests headless in mobupy.exe. Exit code 0 only when every test passed.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File tests\run_tests.ps1 [-Filter T3] [-RealScenes <folder>] [-ProjectRoot <folder>] [-TimeoutSec 600]
# -RealScenes / -ProjectRoot default to the environment variables UEB_REAL_SCENES / UEB_PROJECT_ROOT (no machine paths here).
# -ProjectRoot: the game project holding Tools/motionbuilder/uebridge_project.json (the face tests read its config and files).
param(
    [string]$Filter = '',
    [string]$RealScenes = $(if ($env:UEB_REAL_SCENES) { $env:UEB_REAL_SCENES } else { '' }),
    [string]$ProjectRoot = $(if ($env:UEB_PROJECT_ROOT) { $env:UEB_PROJECT_ROOT } else { '' }),
    [int]$TimeoutSec = 600
)
$ErrorActionPreference = 'Stop'
$mobupy = 'C:\Program Files\Autodesk\MotionBuilder 2025\bin\x64\mobupy.exe'
$entry  = Join-Path $PSScriptRoot 'entry.py'
$out    = Join-Path $env:TEMP ("uebridge_tests\" + (Get-Date -f yyyyMMdd-HHmmss))
New-Item -ItemType Directory -Force "$out\mbconfig" | Out-Null

# The owner's MotionBuilder config must not change; MB_CONFIG_DIR points mobupy at a throwaway one.
$user = "$env:USERPROFILE\Documents\MB\2025\config"
function Get-TreeHash($p) {
    if (-not (Test-Path $p)) { return @() }
    Get-ChildItem $p -Recurse -File -Force | ForEach-Object { "{0}|{1}" -f $_.FullName.Substring($p.Length), (Get-FileHash $_.FullName).Hash }
}
$before = Get-TreeHash $user

$env:MB_CONFIG_DIR = "$out\mbconfig"
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:UEB_OUT = $out
$env:UEB_FILTER = $Filter
$env:UEB_PROJECT_ROOT = $(if ($ProjectRoot -and (Test-Path $ProjectRoot)) { $ProjectRoot } else { '' })
$env:UEB_REAL_SCENES = $(if ($RealScenes -and (Test-Path $RealScenes)) { $RealScenes } else { '' })

Write-Host "output: $out"
$sw = [Diagnostics.Stopwatch]::StartNew()
$p = Start-Process -FilePath $mobupy -ArgumentList @("`"$entry`"") -PassThru -NoNewWindow `
    -RedirectStandardOutput "$out\stdout.txt" -RedirectStandardError "$out\stderr.txt"
$null = $p.Handle  # cache the handle, otherwise ExitCode reads blank after the process ends
$timedOut = $false
if (-not $p.WaitForExit($TimeoutSec * 1000)) {
    $timedOut = $true
    taskkill /T /F /PID $p.Id | Out-Null
}
$p.WaitForExit()
Write-Host ("mobupy exit={0} seconds={1:N1}{2}" -f $p.ExitCode, $sw.Elapsed.TotalSeconds, $(if ($timedOut) { ' TIMEOUT (killed)' } else { '' }))

$failed = 0
$after = Get-TreeHash $user
$diff = Compare-Object $before $after
if ($diff) { Write-Host 'FAIL owner MotionBuilder config changed:'; $diff | Format-Table -AutoSize | Out-String -Width 300 | Write-Host; $failed++ }

$resultFile = Join-Path $out 'result.json'
if (-not (Test-Path $resultFile)) {
    Write-Host "FAIL no result.json (mobupy crashed or was killed); see $out\stdout.txt / stderr.txt"
    Get-Content "$out\stdout.txt" -Tail 30 -ErrorAction SilentlyContinue | Write-Host
    Get-Content "$out\stderr.txt" -Tail 30 -ErrorAction SilentlyContinue | Write-Host
    exit 1
}
$res = Get-Content $resultFile -Raw | ConvertFrom-Json
if ($res.fatal) { Write-Host "FAIL fatal: $($res.fatal)"; $failed++ }
if ($res.setup.F1_error) { Write-Host "FAIL fixture: $($res.setup.F1_error)" }
$n = @{ PASS = 0; FAIL = 0; SKIP = 0; XFAIL = 0 }
foreach ($t in $res.tests) {
    $n[$t.status]++
    Write-Host ("{0,-5} {1,-26} {2,7:N2}s  {3}" -f $t.status, $t.id, $t.seconds, $t.message)
}
$failed += $n.FAIL
Write-Host ("summary: {0} passed, {1} failed, {2} skipped, {3} known issues (XFAIL); output {4}" -f $n.PASS, $n.FAIL, $n.SKIP, $n.XFAIL, $out)
if ($failed -gt 0 -or $timedOut) { exit 1 }
exit 0

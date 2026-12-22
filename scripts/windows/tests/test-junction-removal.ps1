$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "..\junction.ps1")
$root = Join-Path $env:TEMP "jarvis-junction-timeout-test"
$target = Join-Path $root "target"
$link = Join-Path $root "link"
$timeoutTarget = Join-Path $root "timeout-target"
$timeoutLink = Join-Path $root "timeout-link"
New-Item -ItemType Directory -Force -Path $target,$timeoutTarget | Out-Null
try {
    Set-Content -LiteralPath (Join-Path $target "sentinel.txt") -Value "preserve"
    New-Item -ItemType Junction -Path $link -Target $target | Out-Null
    Remove-CurrentJunction -Path $link
    if (Test-Path -LiteralPath $link) { throw "Junction was not removed." }
    if ((Get-Content -LiteralPath (Join-Path $target "sentinel.txt") -Raw).Trim() -ne "preserve") {
        throw "Junction removal deleted its target."
    }

    New-Item -ItemType Junction -Path $timeoutLink -Target $timeoutTarget | Out-Null
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $timedOut = $false
    try {
        Remove-CurrentJunction -Path $timeoutLink -TimeoutMs 500 -CommandProcessor $env:ComSpec -Arguments "/d /c ping -n 12 127.0.0.1 > nul"
    } catch {
        $timedOut = $_.Exception.Message -like "Timed out after 500 ms*"
    }
    $clock.Stop()
    if (-not $timedOut) { throw "The stalled junction command was not reported as a timeout." }
    if ($clock.ElapsedMilliseconds -gt 4000) { throw "Timeout enforcement exceeded the 4-second test ceiling." }
    if (-not (Test-Path -LiteralPath $timeoutLink)) { throw "Timed-out removal unexpectedly removed the junction." }
    Remove-CurrentJunction -Path $timeoutLink
    Write-Output "PASS: junction removal is bounded; timeout is enforced; targets are preserved."
} finally {
    foreach ($path in @($link,$timeoutLink)) {
        if (Test-Path -LiteralPath $path) {
            try { & $env:ComSpec /d /c ('rmdir "' + $path + '"') | Out-Null } catch {}
        }
    }
    Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue
}

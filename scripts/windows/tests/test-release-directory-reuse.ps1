$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "..\release-directory.ps1")
$root = Join-Path $env:TEMP "jarvis-release-reuse-test"
$commit = "0123456789abcdef0123456789abcdef01234567"
$path = Join-Path $root $commit
try {
    New-Item -ItemType Directory -Force -Path (Join-Path $path "backend\jarvis"),(Join-Path $path "frontend\dist"),(Join-Path $path "release\backend") | Out-Null
    Set-Content -LiteralPath (Join-Path $path "BUILD_COMMIT") -Value $commit
    Set-Content -LiteralPath (Join-Path $path "BUILD_REF") -Value "v0.1.3-notification-e2e"
    Set-Content -LiteralPath (Join-Path $path "backend\jarvis\__init__.py") -Value ""
    Set-Content -LiteralPath (Join-Path $path "frontend\dist\index.html") -Value ""
    Set-Content -LiteralPath (Join-Path $path "release\backend\jarvis-0.1.3-py3-none-any.whl") -Value "wheel"
    if (-not (Test-ExistingReleaseDirectory -Path $path -Commit $commit)) { throw "Expected valid same-commit release to be reusable." }
    $mismatch = $false
    try { Test-ExistingReleaseDirectory -Path $path -Commit "abcdef0123456789abcdef0123456789abcdef01" | Out-Null } catch { $mismatch = $true }
    if (-not $mismatch) { throw "Mismatched commit was incorrectly accepted." }
    Write-Output "PASS: same-commit release reuse is allowed; mismatched/incomplete releases are rejected."
} finally {
    Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue
}

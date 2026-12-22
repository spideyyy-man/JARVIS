function Test-ExistingReleaseDirectory {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)][string]$Path,
        [Parameter(Mandatory=$true)][string]$Commit
    )
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) { return $false }
    $commitFile = Join-Path $Path "BUILD_COMMIT"
    $refFile = Join-Path $Path "BUILD_REF"
    $wheelDirectory = Join-Path $Path "release\backend"
    if (-not (Test-Path -LiteralPath $commitFile -PathType Leaf) -or
        -not (Test-Path -LiteralPath $refFile -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $Path "backend\jarvis\__init__.py")) -or
        -not (Test-Path -LiteralPath (Join-Path $Path "frontend\dist\index.html")) -or
        -not (Get-ChildItem -LiteralPath $wheelDirectory -Filter "*.whl" -File -ErrorAction SilentlyContinue)) {
        throw "Existing release directory is incomplete; refusing to overwrite it."
    }
    $existingCommit = (Get-Content -LiteralPath $commitFile -Raw).Trim()
    if ($existingCommit -ne $Commit) {
        throw "Existing release directory commit does not match requested commit; refusing to reuse it."
    }
    return $true
}

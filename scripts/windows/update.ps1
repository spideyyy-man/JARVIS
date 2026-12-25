[CmdletBinding()]
param([switch]$CheckOnly,[string]$InstallRoot = "",[string]$ReleaseTag = "")
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$Api = "https://api.github.com/repos/spideyyy-man/JARVIS"
if (-not $InstallRoot) { $InstallRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path }
else { $InstallRoot = [IO.Path]::GetFullPath($InstallRoot.TrimEnd([IO.Path]::DirectorySeparatorChar,[IO.Path]::AltDirectorySeparatorChar)) }
$Current = Join-Path $InstallRoot "current"
$Releases = Join-Path $InstallRoot "releases"
$Runtime = Join-Path $InstallRoot "runtime\venv"
$Backups = Join-Path $InstallRoot "backups"
$Staging = Join-Path $InstallRoot ".staging"
$Data = Join-Path $env:USERPROFILE ".jarvis"
function Step([string]$Text) { Write-Host ""; Write-Host ("== " + $Text) -ForegroundColor Cyan }
function Current-Ref {
    foreach ($file in @((Join-Path $Current "BUILD_REF"),(Join-Path $InstallRoot "BUILD_REF"))) {
        if (Test-Path $file) { return (Get-Content $file -Raw).Trim() }
    }
    return "unknown"
}
function Copy-Tree([string]$Source,[string]$Destination,[string[]]$Extra=@()) {
    & robocopy $Source $Destination /E /COPY:DAT /DCOPY:DAT /R:1 /W:1 /NFL /NDL /NJH /NJS @Extra | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Copy failed (robocopy $LASTEXITCODE): $Source" }
}
function Integrity-Record([string]$Path,[string]$Relative) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return [ordered]@{ relative=$Relative; exists=$false; length=0; sha256=$null } }
    $item = Get-Item -LiteralPath $Path -Force
    return [ordered]@{ relative=$Relative; exists=$true; length=[long]$item.Length; sha256=(Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
}
function Integrity-Tree([string]$Path,[string]$Prefix) {
    $records = @()
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) { return $records }
    foreach ($file in @(Get-ChildItem -LiteralPath $Path -File -Recurse -Force | Sort-Object FullName)) {
        $relative = $file.FullName.Substring($Path.TrimEnd([char]92,[char]47).Length).TrimStart([char]92,[char]47)
        $records += Integrity-Record $file.FullName ($Prefix + $relative)
    }
    return $records
}
function Integrity-Aggregate($Records) {
    $body = (@($Records | Sort-Object relative | ForEach-Object { "$($_.relative)|$($_.exists)|$($_.length)|$($_.sha256)" }) -join "`n")
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($body))).Replace("-","").ToLowerInvariant() }
    finally { $sha.Dispose() }
}
function Get-IntegritySnapshot {
    $envRecord = Integrity-Record (Join-Path $InstallRoot ".env") ".env"
    $dbRecords = @()
    $dbPath = Join-Path $Data "jarvis.db"
    if (Test-Path -LiteralPath $dbPath -PathType Leaf) {
        $python = Join-Path $Runtime "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $python)) { $python = Join-Path $InstallRoot "backend\.venv\Scripts\python.exe" }
        if (-not (Test-Path -LiteralPath $python)) { throw "Cannot snapshot SQLite database: Python runtime not found." }
        $snapshotPath = Join-Path $Staging ("integrity-db-" + [guid]::NewGuid().ToString("N") + ".sqlite")
        try {
            & $python (Join-Path $PSScriptRoot "sqlite-snapshot.py") $dbPath $snapshotPath
            if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $snapshotPath -PathType Leaf)) {
                throw "Could not create a consistent SQLite online backup for integrity verification."
            }
            $dbRecords += Integrity-Record $snapshotPath "database/jarvis.db"
        } finally {
            Remove-Item -LiteralPath $snapshotPath -Force -ErrorAction SilentlyContinue
        }
    } else {
        $dbRecords += Integrity-Record $dbPath "database/jarvis.db"
    }
    $cacheRecords = @(Integrity-Tree (Join-Path $Data "model-cache") "model-cache/")
    return [ordered]@{ env=$envRecord; database=$dbRecords; database_aggregate_sha256=(Integrity-Aggregate $dbRecords); model_cache=$cacheRecords; model_cache_aggregate_sha256=(Integrity-Aggregate $cacheRecords) }
}
function Compare-Integrity($Before,$After) {
    return ($Before.env.sha256 -eq $After.env.sha256 -and (Integrity-Aggregate $Before.database) -eq (Integrity-Aggregate $After.database) -and (Integrity-Aggregate $Before.model_cache) -eq (Integrity-Aggregate $After.model_cache))
}
. (Join-Path $PSScriptRoot "junction.ps1")
. (Join-Path $PSScriptRoot "release-directory.ps1")
function Jarvis-Pid {
    foreach ($c in @(Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue)) {
        $p = Get-CimInstance Win32_Process -Filter "ProcessId=$($c.OwningProcess)" -ErrorAction SilentlyContinue
        if ($p -and $p.CommandLine -match "jarvis\.desktop_app") { return [int]$p.ProcessId }
    }
    return $null
}
function Stop-Jarvis {
    $matches = @(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match "jarvis\.desktop_app" })
    foreach ($process in $matches) {
        Stop-Process -Id ([int]$process.ProcessId) -Force -ErrorAction SilentlyContinue
    }
    $until = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $until -and (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue)) {
        Start-Sleep -Seconds 1
    }
    if (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue) {
        throw "JARVIS did not release port 8765; refusing to continue."
    }
}
function Start-Jarvis {
    $pythonw = Join-Path $Runtime "Scripts\pythonw.exe"
    if (-not (Test-Path $pythonw)) { throw "Python runtime missing: $pythonw" }
    $previous = $env:PYTHONPATH
    try {
        $env:PYTHONPATH = Join-Path $Current "backend"
        return Start-Process $pythonw "-m jarvis.desktop_app" -WorkingDirectory $InstallRoot -PassThru
    } finally { $env:PYTHONPATH = $previous }
}
# Low on memory, the owner's laptop took 109 s to open the port; giving up sooner rolls back a good update.
function Wait-Healthy([int]$Seconds=300) {
    $until = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $until) {
        try {
            $r = Invoke-WebRequest "http://127.0.0.1:8765/api/health" -UseBasicParsing -TimeoutSec 3
            if ($r.StatusCode -eq 200) { return $true }
        } catch { Start-Sleep 2 }
    }
    return $false
}
Step "Check latest stable GitHub release"
$installedRef = Current-Ref
Write-Host "Installed release: $installedRef"
try {
    $releaseUrl = if ($ReleaseTag) { "$Api/releases/tags/$([uri]::EscapeDataString($ReleaseTag))" } else { "$Api/releases/latest" }
    $release = Invoke-RestMethod $releaseUrl -Headers @{ "User-Agent"="JARVIS-Windows-Updater" } -TimeoutSec 20
    if ($release.draft) { throw "The selected GitHub release is still a draft." }
} catch {
    $code = 0
    if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
    if ($code -eq 404) { Write-Host "No stable release published yet. Nothing changed." -ForegroundColor Yellow; exit 0 }
    throw
}
if ($installedRef -eq $release.tag_name) { Write-Host "Already on latest release $installedRef."; exit 0 }
if ($CheckOnly) { Write-Host "Update available: $($release.tag_name)" -ForegroundColor Green; exit 0 }
$bundle = @($release.assets | Where-Object name -eq "jarvis-windows-bundle.zip") | Select-Object -First 1
$checksum = @($release.assets | Where-Object name -eq "jarvis-windows-bundle.zip.sha256") | Select-Object -First 1
if (-not $bundle -or -not $checksum) { throw "Release is missing its deployment bundle or SHA-256 checksum." }

Step "Check JARVIS is idle before restart"
$healthy = $false
try { $healthy = (Invoke-WebRequest "http://127.0.0.1:8765/api/health" -UseBasicParsing -TimeoutSec 4).StatusCode -eq 200 } catch {}
if ($healthy) {
    $tokenFile = Join-Path $Data "api_token"
    if (-not (Test-Path $tokenFile)) { throw "Cannot verify current JARVIS activity; API token not found." }
    $token = (Get-Content $tokenFile -Raw).Trim()
    $status = Invoke-RestMethod "http://127.0.0.1:8765/api/status" -Headers @{ Authorization="Bearer $token" } -TimeoutSec 8
    if ($status.state -ne "idle" -or $status.active_task -or [int]$status.pending_approvals -gt 0) {
        throw "JARVIS is busy or has pending approvals. Finish the work before updating."
    }
}

$work = Join-Path $Staging ([guid]::NewGuid().ToString("N"))
$payload = Join-Path $work "payload"
$legacy = $null
$venvBackup = $null
$deploymentStarted = $false
$integrityBefore = $null
$integrityEvidence = $null
New-Item -ItemType Directory -Force -Path $payload | Out-Null
try {
    Step "Download and verify release"
    $zip = Join-Path $work "jarvis-windows-bundle.zip"
    $sum = Join-Path $work "jarvis-windows-bundle.zip.sha256"
    Invoke-WebRequest $bundle.browser_download_url -OutFile $zip -UseBasicParsing -TimeoutSec 180
    Invoke-WebRequest $checksum.browser_download_url -OutFile $sum -UseBasicParsing -TimeoutSec 30
    $expected = ((Get-Content $sum -Raw).Trim() -split "\s+")[0].ToLowerInvariant()
    $actual = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($expected -notmatch "^[0-9a-f]{64}$" -or $actual -ne $expected) { throw "SHA-256 mismatch; refusing deployment." }

    Step "Inspect archive paths and required files"
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($zip)
    try {
        foreach ($entry in $archive.Entries) {
            $full = [IO.Path]::GetFullPath((Join-Path $payload $entry.FullName))
            $rootPrefix = [IO.Path]::GetFullPath($payload) + [IO.Path]::DirectorySeparatorChar
            if (-not $full.StartsWith($rootPrefix,[StringComparison]::OrdinalIgnoreCase)) { throw "Unsafe archive entry: $($entry.FullName)" }
        }
    } finally { $archive.Dispose() }
    Expand-Archive -LiteralPath $zip -DestinationPath $payload -Force
    $commit = (Get-Content (Join-Path $payload "BUILD_COMMIT") -Raw).Trim()
    $ref = (Get-Content (Join-Path $payload "BUILD_REF") -Raw).Trim()
    $wheel = Get-ChildItem (Join-Path $payload "release\backend") -Filter "*.whl" -File | Select-Object -First 1
    if ($commit -notmatch "^[0-9a-f]{40}$" -or $ref -ne $release.tag_name -or
        -not (Test-Path (Join-Path $payload "backend\jarvis\__init__.py")) -or
        -not (Test-Path (Join-Path $payload "frontend\dist\index.html")) -or -not $wheel) {
        throw "Bundle does not match expected JARVIS release layout."
    }
    $newPath = Join-Path $Releases $commit
    $reuseExistingRelease = Test-ExistingReleaseDirectory -Path $newPath -Commit $commit
    if ($reuseExistingRelease) { Write-Host "Release commit already exists and is valid; reusing the same-commit release directory." }

    Step "Create rollback snapshot and stable runtime"
    New-Item -ItemType Directory -Force -Path $Releases,(Split-Path $Runtime -Parent),$Backups | Out-Null
    if (Test-Path $Current) {
        $link = Get-Item $Current -Force
        if ($link.LinkType -ne "Junction") { throw "The current path exists but is not a junction." }
        $legacy = [string]$link.Target
        if ($legacy -is [array]) { $legacy = $legacy[0] }
    } else {
        $oldCommit = "legacy-" + (Get-Date -Format "yyyyMMdd-HHmmss")
        $legacy = Join-Path $Releases $oldCommit
        $excluded = @((Join-Path $InstallRoot ".git"),$Staging,$Releases,(Join-Path $InstallRoot "runtime"),$Backups,
            (Join-Path $InstallRoot "backend\.venv"),$Current)
        Copy-Tree $InstallRoot $legacy (@("/XD") + $excluded + @("/XF",".env","jarvis-windows-bundle.zip"))
    }
    $deploymentStarted = $true
    Stop-Jarvis
    Step "Capture protected user-data integrity baseline"
    $integrityBefore = Get-IntegritySnapshot
    $evidenceName = "rollback-integrity-" + ($release.tag_name -replace '[^a-zA-Z0-9.-]','_') + "-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".json"
    $integrityEvidence = Join-Path $Backups $evidenceName
    $oldVenv = Join-Path $InstallRoot "backend\.venv"
    if (-not (Test-Path (Join-Path $Runtime "Scripts\python.exe")) -and (Test-Path (Join-Path $oldVenv "Scripts\python.exe"))) {
        Move-Item $oldVenv $Runtime
    }
    if (-not (Test-Path (Join-Path $Runtime "Scripts\python.exe"))) { throw "No existing Python runtime found; updater will not install a new one." }
    $venvBackup = Join-Path $Backups ("venv-" + $installedRef)
    if (-not (Test-Path $venvBackup)) { Copy-Tree $Runtime $venvBackup }

    if ($reuseExistingRelease) {
        Set-Content -LiteralPath (Join-Path $newPath "BUILD_REF") -Value $ref -Encoding ASCII
        Remove-Item -LiteralPath $payload -Recurse -Force
    } else {
        Move-Item $payload $newPath
    }

    Step "Update the preserved Python runtime"
    $python = Join-Path $Runtime "Scripts\python.exe"
    $newWheel = Get-ChildItem (Join-Path $newPath "release\backend") -Filter "*.whl" -File | Select-Object -First 1 -ExpandProperty FullName
    & $python -m pip install --upgrade $newWheel
    if ($LASTEXITCODE -ne 0) { throw "pip install failed with exit code $LASTEXITCODE." }
    & $python -m pip check
    if ($LASTEXITCODE -ne 0) { throw "Python dependency check failed." }

    Step "Switch active code version"
    Remove-CurrentJunction -Path $Current
    New-Item -ItemType Junction -Path $Current -Target $newPath | Out-Null
    foreach ($name in @("Start-JARVIS-Local.bat","Update-JARVIS.bat")) {
        $source = Join-Path $Current $name
        if (Test-Path $source) { Copy-Item $source (Join-Path $InstallRoot $name) -Force }
    }
    $rootWindowsScripts = Join-Path $InstallRoot "scripts\windows"
    New-Item -ItemType Directory -Force -Path $rootWindowsScripts | Out-Null
    foreach ($name in @("update.ps1","junction.ps1","sqlite-snapshot.py","release-directory.ps1")) {
        $source = Join-Path $Current ("scripts\windows\" + $name)
        if (Test-Path -LiteralPath $source) {
            Copy-Item -LiteralPath $source -Destination (Join-Path $rootWindowsScripts $name) -Force
        }
    }
    $startupVbs = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup\JARVIS.vbs"
    if (Test-Path $startupVbs) {
        $startupScript = @(
            'Set sh = CreateObject("WScript.Shell")',
            ('sh.CurrentDirectory = "' + $InstallRoot + '"'),
            ('sh.Run """' + (Join-Path $InstallRoot "Start-JARVIS-Local.bat") + '""", 0, False')
        ) -join "`r`n"
        Set-Content -LiteralPath $startupVbs -Value $startupScript -Encoding ASCII
    }

    Step "Restart and verify HTTP health"
    $null = Start-Jarvis
    if (-not (Wait-Healthy)) { throw "New version did not become healthy within 5 minutes." }
    Write-Host "Updated to $($release.tag_name), commit $commit." -ForegroundColor Green
    Write-Host "Previous code retained at $legacy"
    Write-Host "The .env file, ~/.jarvis database, and local model directory were not moved."
    Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
} catch {
    Write-Host ("UPDATE FAILED: " + $_.Exception.Message) -ForegroundColor Red
    if (-not $deploymentStarted) {
        Write-Host "No deployment changes were made; the existing JARVIS process was left untouched." -ForegroundColor Yellow
    } else {
      Write-Host "Attempting automatic rollback..." -ForegroundColor Yellow
      try {
        Stop-Jarvis
        $oldVenv = Join-Path $InstallRoot "backend\.venv"
        if (-not (Test-Path (Join-Path $Runtime "Scripts\python.exe")) -and (Test-Path (Join-Path $oldVenv "Scripts\python.exe"))) {
            Move-Item $oldVenv $Runtime
        }
        if ($legacy -and (Test-Path $legacy)) {
            Remove-CurrentJunction -Path $Current
            New-Item -ItemType Junction -Path $Current -Target $legacy | Out-Null
            if ($venvBackup -and (Test-Path $venvBackup)) { Copy-Tree $venvBackup $Runtime @("/MIR") }
            $integrityPassed = $null
            if ($integrityBefore) {
                Step "Verify .env, database and model-cache integrity before restart"
                $integrityAfter = Get-IntegritySnapshot
                $integrityPassed = Compare-Integrity $integrityBefore $integrityAfter
                $evidence = [ordered]@{ release_tag=$release.tag_name; previous_release=$installedRef; checked_at=(Get-Date).ToUniversalTime().ToString("o"); passed=[bool]$integrityPassed; before=$integrityBefore; after=$integrityAfter }
                $evidence | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $integrityEvidence -Encoding UTF8
                Write-Host "Integrity evidence: $integrityEvidence"
                if ($integrityPassed) { Write-Host "PASS: .env, database and model-cache hashes are unchanged." -ForegroundColor Green }
                else { Write-Host "FAIL: protected user-data hashes changed; inspect the evidence file." -ForegroundColor Red }
            }
            $null = Start-Jarvis
            if (Wait-Healthy) { Write-Host "Rollback successful; previous JARVIS is healthy." -ForegroundColor Green }
            else { Write-Host "Previous code restored, but health check did not pass." -ForegroundColor Red }
            if ($integrityPassed -eq $false) { Write-Host "Rollback restored code but user-data integrity verification failed." -ForegroundColor Red }
        } else { Write-Host "No rollback snapshot found. Existing files were not intentionally deleted." -ForegroundColor Red }
      } catch { Write-Host ("ROLLBACK FAILED: " + $_.Exception.Message) -ForegroundColor Red }
    }
    throw
} finally {
    if (Test-Path $work) { Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue }
}

[CmdletBinding()]
param([ValidateSet('start', 'stop', 'restart', 'status')][string]$Action = 'status')

# One command for JARVIS:  jarvis-ctl start | stop | restart | status   (from the project folder or the desktop shortcuts)
# stop = what the tray's Quit does: closes JARVIS's own processes (the app, its floating icon, and the Edge windows that
# use JARVIS's own profile - never your other Edge windows) and unloads its model from Ollama so the ~2.5 GB is freed.
# No command line is ever printed (the JARVIS window's holds its API token).

$ErrorActionPreference = 'Continue'
$root = Resolve-Path (Join-Path $PSScriptRoot '..\..')
$vbs = Join-Path ([Environment]::GetFolderPath('Startup')) 'JARVIS.vbs'

function Get-JarvisProcesses {
    Get-CimInstance Win32_Process | Where-Object {
        ($_.Name -match '^pythonw?\.exe$' -and $_.CommandLine -match 'jarvis\.(desktop_app|overlay)') -or
        ($_.Name -eq 'msedge.exe' -and $_.CommandLine -match '\.jarvis\\ui-profile')
    }
}

function Test-Up([string]$Url, [int]$Timeout = 5) {
    try { $null = Invoke-WebRequest $Url -UseBasicParsing -TimeoutSec $Timeout; $true } catch { $false }
}

function Get-LoadedJarvisModels {
    try { @((Invoke-RestMethod 'http://127.0.0.1:11434/api/ps' -TimeoutSec 10).models | Where-Object { $_.name -like 'jarvis-model*' }) } catch { @() }
}

function Show-Status {
    $procs = @(Get-JarvisProcesses)
    $app = @($procs | Where-Object { $_.CommandLine -match 'desktop_app' }).Count
    $icon = @($procs | Where-Object { $_.CommandLine -match 'overlay' }).Count
    $edge = @($procs | Where-Object { $_.Name -eq 'msedge.exe' }).Count
    $server = Test-Up 'http://127.0.0.1:8765/api/health'
    $ollama = Test-Up 'http://127.0.0.1:11434/api/tags'
    $models = @(Get-LoadedJarvisModels)
    $freeGb = [math]::Round((Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory / 1MB, 1)
    Write-Output ("JARVIS app      : " + $(if ($server) { 'running (http://127.0.0.1:8765)' } elseif ($app) { 'starting or stuck (process up, server not answering)' } else { 'stopped' }))
    Write-Output ("Floating icon   : " + $(if ($icon) { 'on' } else { 'off' }) + "   Window: " + $(if ($edge) { 'open' } else { 'closed' }))
    $listening = { param($port) [bool](Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) }
    Write-Output ("Ollama          : " + $(if ($ollama) { 'running' } elseif (& $listening 11434) { 'running but not answering (laptop too busy; JARVIS uses its built-in rules meanwhile)' } else { 'not running (JARVIS falls back to its built-in rules)' }))
    Write-Output ("Model in memory : " + $(if ($models.Count) { ($models | ForEach-Object { "$($_.name) ($([math]::Round($_.size / 1GB, 1)) GB)" }) -join ', ' } else { 'none loaded (loads on the first request, or at JARVIS start)' }))
    Write-Output ("Free memory     : $freeGb GB" + $(if ($freeGb -lt 3) { '  - low: the model needs ~2.5 GB, answers will be slow or fall back to rules' } else { '' }))
    Write-Output ("Starts with Windows: " + $(if (Test-Path $vbs) { 'yes' } else { 'no (run: backend\.venv\Scripts\python.exe -m jarvis.desktop_app --install-autostart)' }))
    Write-Output ("WhatsApp bridge : " + $(if (Test-Up 'http://127.0.0.1:8080/health' 20) { 'up' } else { 'down or slow' }) +
                  "   Control plane: " + $(if (Test-Up 'http://127.0.0.1:8790/api/health' 10) { 'up' } elseif (& $listening 8790) { 'up but not answering' } else { 'down' }))
}

function Stop-Jarvis {
    $stopped = 0
    foreach ($round in 1..4) {  # Edge helper processes can outlive their parent for a moment: repeat until none are left
        $procs = @(Get-JarvisProcesses)
        if (-not $procs.Count) { break }
        foreach ($p in $procs) { try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; $stopped++ } catch {} }
        Start-Sleep -Seconds 2
    }
    if (-not $stopped) { Write-Output 'JARVIS is not running.' }
    elseif (@(Get-JarvisProcesses).Count) { Write-Output "Stopped $stopped JARVIS processes, but some are still closing - run stop again." }
    else { Write-Output "Stopped JARVIS ($stopped processes)." }
    foreach ($m in Get-LoadedJarvisModels) {  # what Quit does: free the model's memory now instead of after keep_alive
        try {
            $body = @{ model = $m.name; keep_alive = 0 } | ConvertTo-Json
            $null = Invoke-RestMethod 'http://127.0.0.1:11434/api/generate' -Method Post -Body $body -ContentType 'application/json' -TimeoutSec 30
            Write-Output "Unloaded $($m.name) from memory."
        } catch { Write-Output "Could not unload $($m.name): $($_.Exception.Message)" }
    }
}

function Start-Jarvis {
    if (Test-Up 'http://127.0.0.1:8765/api/health') { Write-Output 'JARVIS is already running - bringing its window up.' }
    if (Test-Path $vbs) { Start-Process wscript.exe -ArgumentList "`"$vbs`"" }  # the same hidden start as at sign-in
    else { Start-Process (Join-Path $root 'scripts\windows\start.bat') -WindowStyle Minimized }
    foreach ($i in 1..60) { if (Test-Up 'http://127.0.0.1:8765/api/health' 3) { Write-Output 'JARVIS is up. Say "Hey Jarvis" or press Ctrl+Alt+J.'; return }; Start-Sleep -Seconds 2 }
    Write-Output 'JARVIS did not answer within 2 minutes. See %USERPROFILE%\.jarvis\desktop.log, then: jarvis-ctl status'
}

switch ($Action) {
    'status' { Show-Status }
    'stop' { Stop-Jarvis }
    'start' { Start-Jarvis }
    'restart' { Stop-Jarvis; Start-Sleep -Seconds 3; Start-Jarvis }
}


function Remove-CurrentJunction {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)][string]$Path,
        [int]$TimeoutMs = 5000,
        [string]$CommandProcessor = $env:ComSpec,
        [string]$Arguments = ""
    )
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $link = Get-Item -LiteralPath $Path -Force
    if ($link.LinkType -ne "Junction") {
        throw "The current path is not a junction; refusing to remove it."
    }
    if (-not $Arguments) { $Arguments = '/d /c rmdir "' + $Path + '"' }
    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = $CommandProcessor
    $startInfo.Arguments = $Arguments
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $startInfo
    try {
        if (-not $process.Start()) { throw "Could not start the junction-removal process." }
        if (-not $process.WaitForExit($TimeoutMs)) {
            try {
                $process.Kill()
                $null = $process.WaitForExit(1000)
            } catch {}
            throw "Timed out after $TimeoutMs ms while removing junction '$Path'."
        }
        if ($process.ExitCode -ne 0 -or (Test-Path -LiteralPath $Path)) {
            throw "Could not safely remove junction '$Path' (exit $($process.ExitCode))."
        }
    } finally {
        $process.Dispose()
    }
}

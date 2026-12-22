"""Buttons, menus and fields of the window in front, by name (Windows UI Automation, through the .NET classes that come
with Windows). Finds icon buttons that have no visible words, which reading the screen cannot."""
from __future__ import annotations

import base64
import json
import platform
import subprocess

SCRIPT = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type -Name W -Namespace J -MemberDefinition '[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();[DllImport("user32.dll")] public static extern System.IntPtr GetForegroundWindow();'
[J.W]::SetProcessDPIAware() | Out-Null
$h = [IntPtr]__HWND__
if ($h -eq [IntPtr]::Zero) { $h = [J.W]::GetForegroundWindow() }
$root = [System.Windows.Automation.AutomationElement]::FromHandle($h)
$out = New-Object System.Collections.ArrayList
foreach ($e in $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)) {
  try {
    $c = $e.Current
    $r = $c.BoundingRectangle
    if (-not $c.Name -or $c.IsOffscreen -or -not $c.IsEnabled -or $r.IsEmpty -or $r.Width -lt 2) { continue }
    [void]$out.Add(@{ text = $c.Name; type = $c.ControlType.ProgrammaticName.Replace('ControlType.', ''); x = [int]$r.X; y = [int]$r.Y; w = [int]$r.Width; h = [int]$r.Height })
    if ($out.Count -ge 400) { break }
  } catch {}
}
ConvertTo-Json -Compress -InputObject @($out)
"""


def read_controls(hwnd: int = 0, timeout: int = 15) -> list[dict]:
    """[{"text": name, "type", "x", "y", "w", "h"}] of the window (default: the one in front). Empty when this is not
    Windows or the app exposes nothing - the caller then reads the screen instead."""
    if platform.system() != "Windows":
        return []
    try:
        # encoded, not piped: fed through stdin, PowerShell runs a script line by line and silently drops its blocks
        code = base64.b64encode(SCRIPT.replace("__HWND__", str(int(hwnd))).encode("utf-16-le")).decode()
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", code],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
        found = json.loads(out.stdout.strip() or "[]")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return []
    return [c for c in found if isinstance(c, dict)]

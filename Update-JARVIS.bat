@echo off
setlocal
set "JARVIS_ROOT=%~dp0"
if exist "%JARVIS_ROOT%current\scripts\windows\update.ps1" (
  set "UPDATER=%JARVIS_ROOT%current\scripts\windows\update.ps1"
) else (
  set "UPDATER=%JARVIS_ROOT%scripts\windows\update.ps1"
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%UPDATER%" -InstallRoot "%JARVIS_ROOT:~0,-1%" %*
if errorlevel 1 (
  echo.
  echo JARVIS update failed. Review the error above.
  pause
)

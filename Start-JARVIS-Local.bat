@echo off
setlocal
set "JARVIS_ROOT=%~dp0"
cd /d "%JARVIS_ROOT%"
if exist "%JARVIS_ROOT%current\backend\jarvis\__init__.py" (
  set "PYTHONPATH=%JARVIS_ROOT%current\backend"
) else (
  set "PYTHONPATH=%JARVIS_ROOT%backend"
)
if exist "%JARVIS_ROOT%runtime\venv\Scripts\pythonw.exe" (
  "%JARVIS_ROOT%runtime\venv\Scripts\pythonw.exe" -m jarvis.desktop_app %*
) else if exist "%JARVIS_ROOT%backend\.venv\Scripts\pythonw.exe" (
  "%JARVIS_ROOT%backend\.venv\Scripts\pythonw.exe" -m jarvis.desktop_app %*
) else (
  echo JARVIS Python environment not found. Run the updater or setup script.
  pause
  exit /b 1
)

@echo off
rem jarvis-ctl start | stop | restart | status   (status when nothing is given)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\windows\jarvis.ps1" %*
if "%~1"=="" pause

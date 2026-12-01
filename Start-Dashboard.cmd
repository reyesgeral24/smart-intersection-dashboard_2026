@echo off
setlocal
cd /d "%~dp0"
set "DITTO_PASSWORD=ditto"
set "DITTO_DEVOPS_PASSWORD=foobar"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_dashboard.ps1"
if errorlevel 1 pause
@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0studio.ps1" uninstall
set EC=%errorlevel%
pause
exit /b %EC%

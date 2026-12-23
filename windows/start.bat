@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0studio.ps1" start
set EC=%errorlevel%
if not "%EC%"=="0" pause
exit /b %EC%

@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0studio.ps1" install
set EC=%errorlevel%
if not "%EC%"=="0" pause
exit /b %EC%

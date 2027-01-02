@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0pearl-ai.ps1" %*
exit /b %ERRORLEVEL%

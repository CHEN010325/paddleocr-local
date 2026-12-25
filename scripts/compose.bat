@echo off
setlocal
REM Docker Compose with the settings of the present deployment, for example: scripts\compose.bat logs -f
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0manage.ps1" compose %*
set EXIT_CODE=%ERRORLEVEL%
exit /b %EXIT_CODE%

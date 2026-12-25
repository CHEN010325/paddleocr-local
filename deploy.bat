@echo off
setlocal
REM Create the containers and start the WebUI. Usage: deploy.bat [environment file]
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\manage.ps1" deploy %*
set EXIT_CODE=%ERRORLEVEL%
echo.
if not "%PANDOCR_NO_PAUSE%"=="1" pause
exit /b %EXIT_CODE%

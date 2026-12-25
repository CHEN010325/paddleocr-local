@echo off
setlocal
REM Check the WebUI and the selected model. Usage: test-connection.bat [environment file]
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\manage.ps1" test %*
set EXIT_CODE=%ERRORLEVEL%
echo.
if not "%PANDOCR_NO_PAUSE%"=="1" pause
exit /b %EXIT_CODE%

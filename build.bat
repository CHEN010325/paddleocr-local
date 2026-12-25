@echo off
setlocal
REM Build or pull the images. Usage: build.bat [environment file]
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\manage.ps1" build %*
set EXIT_CODE=%ERRORLEVEL%
echo.
if not "%PANDOCR_NO_PAUSE%"=="1" pause
exit /b %EXIT_CODE%

@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\deploy.ps1" %*
set "cutapp_exit_code=%errorlevel%"
if not "%cutapp_exit_code%"=="0" (
    echo.
    echo CutAPP deployment failed. Review the message above.
    pause
)
exit /b %cutapp_exit_code%

@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start.ps1" %*
set "cutapp_exit_code=%errorlevel%"
if not "%cutapp_exit_code%"=="0" (
    echo.
    echo CutAPP failed to start. Run deploy.cmd again if the installation is incomplete.
    pause
)
exit /b %cutapp_exit_code%

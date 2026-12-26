@echo off
setlocal
cd /d "%~dp0"
echo Allow NEXUS Dungeon on trusted private Wi-Fi only - TCP 5173.
echo Approve the Windows administrator prompt to add the scoped firewall rule.
powershell.exe -NoProfile -Command "$p = Start-Process powershell.exe -Verb RunAs -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File ""%~dp0scripts\Enable-Phone-Access.ps1""' -Wait -PassThru; exit $p.ExitCode"
if errorlevel 1 (
    echo Phone access was not enabled. Administrator approval is required.
    pause
    exit /b 1
)
echo Done. Start NEXUS and open its LAN address from your phone on the same Wi-Fi.
pause

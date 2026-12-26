@echo off
setlocal EnableExtensions
set "PYTHONPATH="
set "PYTHONHOME="
cd /d "%~dp0"
title NEXUS Dungeon launcher
set "PY=%~dp0backend\venv\Scripts\python.exe"
if not exist "%PY%" goto missing_python
"%PY%" -E "%~dp0scripts\launch_nexus.py" %*
set "RESULT=%ERRORLEVEL%"
if "%RESULT%"=="0" exit /b 0
if not "%~1"=="" exit /b %RESULT%
echo.
echo See CONTRIBUTING.md for setup steps.
pause
exit /b %RESULT%

:missing_python
echo ERROR [missing-runtime]: backend\venv\Scripts\python.exe not found.
echo Install Python 3.12, then from this folder run:
echo   py -3.12 -m venv backend\venv
echo   backend/venv/Scripts/python.exe -E -m pip install -r backend/requirements.txt
echo No services, installs or model downloads were started.
echo See CONTRIBUTING.md for setup steps.
if not "%~1"=="" exit /b 2
pause
exit /b 2

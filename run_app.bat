@echo off
rem Starts the attendance app and opens it in your browser. Nothing leaves this computer.
title Client-office attendance
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo The Python environment is missing. See "Setup" in README.md.
    pause
    exit /b 1
)

rem server.py opens the browser itself. If an older copy of the app is still running, it is
rem stopped and this one takes its place, so the browser always gets the current version.
rem Close this window to stop the app.
".venv\Scripts\python.exe" server.py --replace-older %*
if errorlevel 1 pause

@echo off
setlocal EnableExtensions
title Telegram Group Relay Bot - Background Start
cd /d "%~dp0"

rem If pythonw.exe is not on PATH, set the full path here, e.g.:
rem   set "PYTHONW=C:\Python310\pythonw.exe"
set "PYTHONW=pythonw"

where %PYTHONW% >nul 2>nul
if errorlevel 1 (
    echo [ERROR] pythonw.exe not found. Install Python 3.8+ and add it to PATH.
    pause
    exit /b 1
)

echo Checking dependencies...
python -m pip install -r requirements.txt --quiet
if errorlevel 1 (
    echo [ERROR] Failed to install dependencies. Try manually:
    echo        python -m pip install -r requirements.txt
    pause
    exit /b 1
)

echo Starting bot in background (log file: bot.log)...
start "" /b "%PYTHONW%" bot.py

echo.
echo [DONE] Bot launched in the background (pythonw).
echo   - View log : type bot.log
echo   - Stop bot : stop.bat
echo   - This window can be closed; the bot keeps running.
echo.
exit /b 0

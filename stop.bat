@echo off
setlocal EnableExtensions
title Telegram Group Relay Bot - Stop
cd /d "%~dp0"

if not exist bot.pid (
    echo [INFO] bot.pid not found. The bot is probably not running.
    pause
    exit /b 1
)

set /p PID=<bot.pid
if not defined PID (
    echo [INFO] bot.pid is empty; nothing to stop.
    if exist bot.pid del bot.pid >nul 2>nul
    pause
    exit /b 1
)

echo Stopping bot (PID %PID%)...
taskkill /PID %PID% /F >nul 2>nul
if errorlevel 1 (
    echo [INFO] Process not found; it may already be stopped.
) else (
    echo [DONE] Bot stopped.
)

if exist bot.pid del bot.pid >nul 2>nul

echo.
echo Note: If it does not stop, check Task Manager for leftover pythonw.exe / bot.py.
pause
endlocal
exit /b 0

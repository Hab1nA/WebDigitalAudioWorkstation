@echo off
title stop drumscribe server
set "FOUND="
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8768" ^| findstr "LISTENING"') do (
    echo Stopping drumscribe server, PID %%p ...
    taskkill /T /F /PID %%p >nul 2>&1
    set "FOUND=1"
)
if not defined FOUND (
    echo No drumscribe server is listening on port 8768.
) else (
    echo Stopped.
)
timeout /t 2 >nul
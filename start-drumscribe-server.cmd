@echo off
title drumscribe server (port 8768)
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"

netstat -ano | findstr ":8768" | findstr "LISTENING" >nul
if not errorlevel 1 (
    echo Port 8768 is already in use - drumscribe may already be running.
    echo Opening http://127.0.0.1:8768/ ...
    start "" "http://127.0.0.1:8768/"
    timeout /t 2 >nul
    exit /b 0
)

cd /d "C:\Users\XKZ\Documents\VSCode Projects\WebDigitalAudioWorkstation"
".venv\Scripts\python.exe" -m drumscribe.ui --host 0.0.0.0 --port 8768 --library "C:\Users\XKZ\Documents\VSCode Projects\WebDigitalAudioWorkstation\library"
echo.
echo The server has stopped. Press any key to close this window.
pause >nul
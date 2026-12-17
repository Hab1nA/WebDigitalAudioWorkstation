@echo off
title drumscribe workbench (port 8768)
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"

netstat -ano | findstr ":8768" | findstr "LISTENING" >nul
if not errorlevel 1 (
    echo Port 8768 is already in use - drumscribe workbench may already be running.
    echo Opening http://127.0.0.1:8768/ ...
    start "" "http://127.0.0.1:8768/"
    timeout /t 2 >nul
    exit /b 0
)

cd /d "C:\Users\XKZ\Documents\VSCode Projects\WebDigitalAudioWorkstation"
set "PYTHONUTF8=1"
start "" powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 2; Start-Process 'http://127.0.0.1:8768/'"
".venv\Scripts\python.exe" -m drumscribe.ui --host 127.0.0.1 --port 8768 --projects "C:\Users\XKZ\Documents\VSCode Projects\WebDigitalAudioWorkstation\projects"
echo.
echo The server has stopped. Press any key to close this window.
pause >nul

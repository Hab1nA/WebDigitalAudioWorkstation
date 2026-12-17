@echo off
rem Open the drumscribe workbench as a desktop window (native WebView2 shell, no browser).
rem If a workbench server is already listening on port 8768, the window attaches to it.
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Cannot find .venv\Scripts\pythonw.exe - run: uv sync
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m drumscribe.ui.desktop --projects "%~dp0projects" %*

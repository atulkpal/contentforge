@echo off
rem ContentForge launcher: starts the worker (if it is not already running),
rem then the UI. Double-clicking twice is safe: the worker's lock lets only
rem one instance run, and a second one exits straight away.
cd /d "%~dp0"
if not exist ".venv\Scripts\streamlit.exe" (
    echo Virtual environment not found. Run setup_windows.bat first.
    pause
    exit /b 1
)

rem The worker gets its own minimised console so its log stays visible.
rem If the logon Scheduled Task already started it, this copy exits at once.
start "ContentForge Worker" /min ".venv\Scripts\python.exe" worker.py

call .venv\Scripts\activate.bat
streamlit run app.py --server.address localhost

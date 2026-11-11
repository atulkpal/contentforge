@echo off
cd /d "%~dp0"
py -3 -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt
python -m playwright install chromium
if not exist data mkdir data
if not exist downloads mkdir downloads
if not exist logs mkdir logs
echo Setup complete. Run run_contentforge.bat to launch.
pause

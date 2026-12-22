@echo off
cd /d "%~dp0"
if not exist .venv python -m venv .venv
call .venv\Scripts\activate.bat
pip install -q -e ".[image]"
if errorlevel 1 (echo Install failed. Please check that Python 3.11+ is installed. & pause & exit /b 1)
set PYTHONUTF8=1
set DEMO_MODE=1
set HARVEST_DB=demo.db
if not exist demo.db python -m harvestloop.demo
start "" http://localhost:8000
uvicorn harvestloop.app:app
pause

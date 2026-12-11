@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [myAISky] Installing dependencies...
python -m pip install -q -r requirements.txt
if errorlevel 1 (
    echo [myAISky] Dependency install failed. Is Python installed and on PATH?
    pause
    exit /b 1
)

echo [myAISky] Starting server: http://127.0.0.1:8000
start "" http://127.0.0.1:8000
python -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
pause

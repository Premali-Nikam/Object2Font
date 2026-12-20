@echo off
setlocal
title Object2Font Studio Server
cd /d "%~dp0"

echo ========================================================
echo   Object2Font - AI Object Lettering to Font Studio
echo ========================================================
echo.

if not exist "backend\.venv\Scripts\python.exe" (
    echo [1/2] Creating Python virtual environment...
    py -3.13 -m venv backend\.venv
    backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
)

echo [Starting] Launching server at http://127.0.0.1:8000 ...
start "" http://127.0.0.1:8000
backend\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload

@echo off
title ATLAS Launcher

echo.
echo  Starting ATLAS...
echo.

start "ATLAS Backend" cmd /k "cd /d "%~dp0backend" && ..\.venv\Scripts\python.exe -m uvicorn atlas.api.main:app --host 127.0.0.1 --port 8000"
start "ATLAS Frontend" cmd /k "cd /d "%~dp0frontend" && npm run dev"

timeout /t 4 /nobreak >nul
start http://localhost:5173

echo.
echo  ATLAS is starting!
echo  Backend:  http://127.0.0.1:8000   Frontend: http://localhost:5173
echo  Keep both terminal windows open.
echo.
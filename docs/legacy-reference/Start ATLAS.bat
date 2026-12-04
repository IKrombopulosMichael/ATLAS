
@echo off
title ATLAS Launcher

echo.
echo  Starting ATLAS...
echo.

start "ATLAS Backend" cmd /k "cd /d ""%~dp0"" && .venv\Scripts\python.exe -m uvicorn app.main:app --reload"

start "ATLAS Frontend" cmd /k "cd /d ""%~dp0frontend"" && npm run dev"

timeout /t 3 /nobreak >nul

start http://localhost:5173

echo.
echo  ATLAS is starting!
echo  Keep both terminal windows open.
echo.

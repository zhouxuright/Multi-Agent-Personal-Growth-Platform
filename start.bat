@echo off
chcp 65001 >nul
title LifeOS Launcher

echo ============================================
echo   LifeOS - Multi-Agent Growth OS
echo ============================================
echo.

if not exist "%~dp0backend\.venv\Scripts\python.exe" (
  echo [ERROR] backend venv not found.
  echo Run: cd backend ^&^& python -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
  pause
  exit /b 1
)

if not exist "%~dp0frontend\node_modules" (
  echo [ERROR] frontend node_modules not found.
  echo Run: cd frontend ^&^& npm install
  pause
  exit /b 1
)

echo [1/2] Starting FastAPI on http://127.0.0.1:8000 ...
start "LifeOS Backend" cmd /k "cd /d %~dp0backend && .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000"

timeout /t 4 >nul

echo [2/2] Starting Vite on http://127.0.0.1:5173 ...
start "LifeOS Frontend" cmd /k "cd /d %~dp0frontend && npm run dev"

timeout /t 5 >nul

echo.
echo Opening browser...
start http://127.0.0.1:5173

echo.
echo Done. Close the two terminal windows to stop the services.

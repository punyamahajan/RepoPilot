@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run setup.bat first.
  exit /b 1
)
echo Starting the Watchdog worker in a separate window ...
start "CodeImpact Watchdog" ".venv\Scripts\python.exe" -m codeimpact.worker
echo Starting the dashboard. Open http://127.0.0.1:5050/#commandCentre
echo Press Ctrl+C in this window to stop the dashboard.
".venv\Scripts\python.exe" dashboard\app.py
endlocal

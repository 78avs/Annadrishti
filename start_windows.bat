@echo off
cd /d "%~dp0"
if not exist ".venv-dashboard\Scripts\python.exe" (
  echo Run setup_windows.bat first.
  pause
  exit /b 1
)
".venv-dashboard\Scripts\python.exe" dashboard\start_dashboard.py --open
pause

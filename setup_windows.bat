@echo off
cd /d "%~dp0"
set "PY="
for %%V in (3.13 3.12 3.11 3.14) do if not defined PY (
  py -%%V -c "import venv" >nul 2>&1 && set "PY=py -%%V"
)
if not defined PY (
  python -c "import sys, venv; sys.exit(sys.version_info < (3, 11))" >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo Python 3.11 or newer was not found. Install it from https://www.python.org/downloads/ and run this again.
  pause
  exit /b 1
)
%PY% setup_dashboard.py
pause

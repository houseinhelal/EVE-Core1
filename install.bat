@echo off
REM EVE one-click install for Windows (zero budget)
where python >nul 2>nul
if errorlevel 1 (
  echo Python is not installed. Install it free from python.org, then run this again.
  pause
  exit /b 1
)
echo Starting EVE...
python -m eve.main --gui
pause

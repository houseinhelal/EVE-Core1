@echo off
REM EVE launcher for Windows - double click to run
where python >nul 2>nul
if errorlevel 1 (
  echo Python is not installed.
  echo Install it free from https://www.python.org/downloads/
  echo Tick "Add Python to PATH", then double-click this file again.
  pause
  exit /b 1
)
cd /d %~dp0
python -m eve.main --gui
pause

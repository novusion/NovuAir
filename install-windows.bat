@echo off
rem NovuAir: install for Windows (tray icon, runs in the background, starts at sign-in)
cd /d "%~dp0"
set PY=py
where py >nul 2>nul || set PY=python
%PY% --version >nul 2>nul || (
  echo Python was not found. Install it from https://www.python.org/downloads/ and run this again.
  pause
  exit /b 1
)
echo Installing the tray icon support ^(pystray, Pillow^)...
%PY% -m pip install --user --quiet -r requirements.txt
%PY% drop.py --install
pause

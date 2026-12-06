@echo off
rem NovuAir: stop it and remove it from Windows startup
cd /d "%~dp0"
set PY=py
where py >nul 2>nul || set PY=python
%PY% drop.py --uninstall
pause

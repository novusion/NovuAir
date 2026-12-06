@echo off
rem NovuAir in a console window (for troubleshooting)
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (py drop.py) else (python drop.py)
pause

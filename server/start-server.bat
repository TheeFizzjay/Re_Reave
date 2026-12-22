@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 reave_server.py %*
) else (
  python reave_server.py %*
)

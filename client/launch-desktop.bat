@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul
  if not errorlevel 1 goto run_py
)
where python >nul 2>nul
if not errorlevel 1 (
  python -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul
  if not errorlevel 1 goto run_python
)
echo Python 3.8 or newer is required. Install Python 3 from https://www.python.org/downloads/windows/
pause
exit /b 1
:run_py
py -3 "%SCRIPT_DIR%desktop_launcher.py" %*
goto finished
:run_python
python "%SCRIPT_DIR%desktop_launcher.py" %*
:finished
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" pause
exit /b %RESULT%

@echo off
setlocal
set "SCRIPT_DIR=%~dp0"
where py >nul 2>nul
if not errorlevel 1 (
  py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
  if not errorlevel 1 goto run_py
)
where python >nul 2>nul
if not errorlevel 1 (
  python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
  if not errorlevel 1 goto run_python
)
echo Python 3.10 or newer is required.
pause
exit /b 1
:run_py
set "PYTHON=py -3"
goto dependencies
:run_python
set "PYTHON=python"
:dependencies
%PYTHON% -c "import sys, discord, aiohttp; from discord import app_commands; version=getattr(discord, 'version_info', (0, 0)); sys.exit(0 if (2, 4) <= tuple(version[:2]) < (3, 0) else 1)" >nul 2>nul
if not errorlevel 1 goto start
echo Installing Discord bot dependencies with the selected Python interpreter...
if exist "%SCRIPT_DIR%requirements.txt" (
  %PYTHON% -m pip install --disable-pip-version-check -r "%SCRIPT_DIR%requirements.txt"
) else (
  %PYTHON% -m pip install --disable-pip-version-check "discord.py>=2.4,<3"
)
if errorlevel 1 (
  echo Dependency installation failed. Check the pip error above and your internet connection.
  pause
  exit /b 1
)
:start
%PYTHON% "%SCRIPT_DIR%bot.py"
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" pause
exit /b %RESULT%

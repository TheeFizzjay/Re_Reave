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
echo Python 3.10 or newer is required. Install Python from python.org and reopen this window.
pause
exit /b 1
:run_py
set "PYTHON=py -3"
goto launcher
:run_python
set "PYTHON=python"
:launcher
if exist "%SCRIPT_DIR%launcher.py" goto run_launcher
if /I "%REAVE_BOT_NO_UPDATE%"=="1" goto dependencies
if /I "%REAVE_BOT_NO_UPDATE%"=="true" goto dependencies
echo Downloading the bot launcher from GitHub...
%PYTHON% -c "import base64,hashlib,json,os,pathlib,urllib.parse,urllib.request; root=pathlib.Path(os.environ['SCRIPT_DIR']); repo=os.environ.get('REAVE_BOT_REPO','TheeFizzjay/Re_Reave'); ref=os.environ.get('REAVE_BOT_BRANCH','arena/2c7706d6-re-reave'); url='https://api.github.com/repos/'+repo+'/contents/discord_bot/launcher.py?ref='+urllib.parse.quote(ref,safe=''); req=urllib.request.Request(url,headers={'User-Agent':'Reave-Bot','Accept':'application/vnd.github+json'}); data=json.load(urllib.request.urlopen(req,timeout=8)); content=base64.b64decode(data['content']); assert hashlib.sha1(b'blob '+str(len(content)).encode()+b'\0'+content).hexdigest()==data['sha']; temporary=root/'launcher.py.tmp'; temporary.write_bytes(content); temporary.replace(root/'launcher.py')" >nul 2>nul
if exist "%SCRIPT_DIR%launcher.py" goto run_launcher
echo Could not download the launcher; starting the existing bot if its dependencies are installed.
goto dependencies
:run_launcher
%PYTHON% "%SCRIPT_DIR%launcher.py" %*
set "RESULT=%ERRORLEVEL%"
goto finish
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
:finish
if not "%RESULT%"=="0" pause
exit /b %RESULT%

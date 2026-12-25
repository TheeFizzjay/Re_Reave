#!/bin/sh
set -eu
SCRIPT_DIR=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
export SCRIPT_DIR
PYTHON=python3
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  if command -v pkg >/dev/null 2>&1; then
    echo "Installing Python with Termux pkg..."
    pkg install -y python
  fi
fi
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "Python 3.10 or newer is required." >&2
  exit 1
fi
if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
  echo "Python 3.10 or newer is required." >&2
  exit 1
fi
case "${PREFIX:-}" in *com.termux*) TERMUX=1 ;; *) TERMUX=${TERMUX_VERSION:+1} ;; esac
if [ "${REAVE_BOT_VENV:-$TERMUX}" = "1" ]; then
  VENV=${REAVE_BOT_VENV_PATH:-$SCRIPT_DIR/.venv}
  if [ "${TERMUX:-0}" = "1" ] && [ -z "${REAVE_BOT_VENV_PATH:-}" ]; then
    VENV="${HOME:-${PREFIX:-$SCRIPT_DIR}}/.local/share/reave-bot/venv"
  fi
  if [ ! -x "$VENV/bin/python" ]; then
    echo "Creating the bot's Python environment at $VENV..."
    if [ "${TERMUX:-0}" = "1" ]; then
      if ! mkdir -p "$(dirname "$VENV")" || ! "$PYTHON" -m venv --system-site-packages "$VENV"; then
        echo "Could not create a virtual environment; using the system Python instead." >&2
      fi
    elif ! "$PYTHON" -m venv "$VENV"; then
      echo "Could not create a virtual environment; using the system Python instead." >&2
    fi
  fi
  if [ -x "$VENV/bin/python" ]; then PYTHON="$VENV/bin/python"; fi
fi
if [ ! -f "$SCRIPT_DIR/launcher.py" ]; then
  if [ "${REAVE_BOT_NO_UPDATE:-0}" != "1" ] && [ "${REAVE_BOT_NO_UPDATE:-0}" != "true" ]; then
    echo "Downloading the bot launcher from GitHub..."
    "$PYTHON" -c "import base64,hashlib,json,os,pathlib,urllib.parse,urllib.request; root=pathlib.Path(os.environ['SCRIPT_DIR']); repo=os.environ.get('REAVE_BOT_REPO','TheeFizzjay/Re_Reave'); ref=os.environ.get('REAVE_BOT_BRANCH','arena/2c7706d6-re-reave'); url='https://api.github.com/repos/'+repo+'/contents/discord_bot/launcher.py?ref='+urllib.parse.quote(ref,safe=''); req=urllib.request.Request(url,headers={'User-Agent':'Reave-Bot','Accept':'application/vnd.github+json'}); data=json.load(urllib.request.urlopen(req,timeout=8)); content=base64.b64decode(data['content']); assert hashlib.sha1(b'blob '+str(len(content)).encode()+b'\0'+content).hexdigest()==data['sha']; temporary=root/'launcher.py.tmp'; temporary.write_bytes(content); temporary.replace(root/'launcher.py')" 2>/dev/null || true
  fi
fi
if [ -f "$SCRIPT_DIR/launcher.py" ]; then
  exec "$PYTHON" "$SCRIPT_DIR/launcher.py" "$@"
fi
echo "Could not download the launcher; starting the existing bot if its dependencies are installed." >&2
if ! "$PYTHON" -c 'import discord, aiohttp; from discord import app_commands; assert (2, 4) <= tuple(discord.version_info[:2]) < (3, 0)' >/dev/null 2>&1; then
  if [ -f "$SCRIPT_DIR/requirements.txt" ]; then
    "$PYTHON" -m pip install --disable-pip-version-check -r "$SCRIPT_DIR/requirements.txt"
  else
    "$PYTHON" -m pip install --disable-pip-version-check 'discord.py>=2.4,<3'
  fi
fi
exec "$PYTHON" "$SCRIPT_DIR/bot.py" "$@"

#!/bin/sh
set -eu
SCRIPT_DIR=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
if ! command -v python3 >/dev/null 2>&1; then
  if command -v pkg >/dev/null 2>&1; then
    echo "Installing Python for Termux..."
    pkg install -y python
  else
    echo "Run this script in Termux, or use start-bot.sh on Linux/macOS." >&2
    exit 1
  fi
fi
if [ "${REAVE_BOT_WAKE_LOCK:-1}" != "0" ] && command -v termux-wake-lock >/dev/null 2>&1; then
  if termux-wake-lock; then
    trap 'termux-wake-unlock >/dev/null 2>&1 || true' 0
  fi
fi
sh "$SCRIPT_DIR/start-bot.sh" "$@"

#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -f .env ]; then
  echo "Missing .env. Copy .env.example to .env and fill in BOT_TOKEN and PRINTER_USER_ID."
  exit 1
fi
set -a
. ./.env
set +a
if [ -n "${TELEGRAM_WEBHOOK_SECRET:-}" ] && [ "${ALLOW_LOCAL_POLLING:-0}" != "1" ]; then
  echo "The bot is hosted on Vercel. Local polling was not started."
  exit 1
fi
exec python3 bot.py

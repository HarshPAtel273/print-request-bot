"""Vercel endpoint for Telegram webhook updates."""

import json
import logging
import os
import secrets
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import PrintBot, TelegramAPI, TelegramError  # noqa: E402
from postgres_storage import PostgresStore  # noqa: E402


LOG = logging.getLogger("print_bot.webhook")
MAX_UPDATE_BYTES = 1_000_000
_schema_ready = False


class handler(BaseHTTPRequestHandler):
    def respond(self, status, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.respond(200, {"service": "print-request-bot", "status": "up"})

    def do_POST(self):
        expected = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
        provided = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not expected or not secrets.compare_digest(provided, expected):
            self.respond(403, {"error": "forbidden"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.respond(400, {"error": "invalid content length"})
            return
        if not 0 < length <= MAX_UPDATE_BYTES:
            self.respond(413, {"error": "invalid update size"})
            return
        try:
            update = json.loads(self.rfile.read(length))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.respond(400, {"error": "invalid json"})
            return
        update_id = update.get("update_id") if isinstance(update, dict) else None
        if not isinstance(update_id, int):
            self.respond(400, {"error": "missing update id"})
            return
        database_url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
        token = os.environ.get("BOT_TOKEN")
        printer_id = os.environ.get("PRINTER_USER_ID")
        if not database_url or not token or not printer_id or not printer_id.isdigit():
            LOG.error("Required deployment configuration is missing")
            self.respond(503, {"error": "service unavailable"})
            return
        store = None
        try:
            global _schema_ready
            store = PostgresStore(database_url)
            if not _schema_ready:
                store.initialize()
                _schema_ready = True
            if not store.has_update(update_id):
                bot = PrintBot(TelegramAPI(token), store, printer_id,
                               web_app_url=os.environ.get("WEB_APP_URL"))
                try:
                    bot.handle(update)
                except TelegramError as exc:
                    # Telegram rejected a reply (blocked bot, deleted chat, stale button). Retrying
                    # would repeat already-saved work and can stall the queue, so acknowledge it,
                    # as the local polling runner does.
                    LOG.warning("Webhook update %s: Telegram error: %s", update_id, exc)
                store.mark_update(update_id)
            self.respond(200, {"ok": True})
        except Exception as exc:
            # Avoid logging database connection strings or bot tokens.
            LOG.error("Webhook update %s failed (%s)", update_id, type(exc).__name__)
            self.respond(500, {"error": "update failed"})
        finally:
            if store is not None:
                store.close()

"""Vercel API for the signed Telegram Mini App."""

import json
import logging
import os
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import PrintBot, TelegramAPI  # noqa: E402
from miniapp_service import (AppError, finish_upload, printer_action, public_ticket, send_original,
                             state, submit_request, verify_init_data)  # noqa: E402
from postgres_storage import PostgresStore  # noqa: E402


LOG = logging.getLogger("print_bot.miniapp")
MAX_BODY_BYTES = 64_000
_schema_ready = False


class handler(BaseHTTPRequestHandler):
    def respond(self, code, body):
        data = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.run_action()

    def do_POST(self):
        self.run_action()

    def run_action(self):
        token = os.environ.get("BOT_TOKEN", "")
        printer = os.environ.get("PRINTER_USER_ID", "")
        database_url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
        if not token or not printer.isdigit() or not database_url:
            self.respond(503, {"error": "The print desk is temporarily unavailable."})
            return
        try:
            user_id = verify_init_data(self.headers.get("X-Telegram-Init-Data", ""), token)
            if self.command == "POST":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    raise AppError("Invalid request size.") from None
                if not 0 < length <= MAX_BODY_BYTES:
                    raise AppError("Request is too large.", 413)
                try:
                    body = json.loads(self.rfile.read(length))
                except (ValueError, UnicodeDecodeError):
                    raise AppError("Invalid request data.") from None
                if not isinstance(body, dict):
                    raise AppError("Invalid request data.")
            else:
                body = None
            store = None
            try:
                global _schema_ready
                store = PostgresStore(database_url)
                if not _schema_ready:
                    store.initialize()
                    _schema_ready = True
                bot = PrintBot(TelegramAPI(token), store, int(printer),
                               web_app_url=os.environ.get("WEB_APP_URL"))
                path = urlparse(self.path)
                if self.command == "GET" and path.path == "/api/app":
                    params = parse_qs(path.query)
                    if "ticket_id" in params:
                        try:
                            ticket_id = int(params["ticket_id"][0])
                        except (ValueError, IndexError):
                            raise AppError("Invalid ticket number.") from None
                        ticket = store.get_ticket(ticket_id)
                        if not ticket or not (bot.is_printer(user_id) or user_id == ticket["requester_id"]):
                            raise AppError("Ticket not found.", 404)
                        result = {"ticket": public_ticket(ticket)}
                    else:
                        result = state(store, user_id, bot.is_printer(user_id), bot.is_reporter(user_id))
                elif self.command == "POST" and path.path == "/api/app":
                    kind = body.get("kind")
                    if kind == "submit":
                        result = submit_request(bot, store, user_id, body)
                    elif kind == "finish_upload":
                        result = finish_upload(bot, store, user_id)
                    elif kind == "action":
                        result = printer_action(bot, store, user_id, body)
                    elif kind == "send_file":
                        result = send_original(bot, store, user_id, body.get("ticket_id"))
                    else:
                        raise AppError("Unknown action.")
                else:
                    raise AppError("Page not found.", 404)
                self.respond(200, result)
            finally:
                if store is not None:
                    store.close()
        except AppError as exc:
            self.respond(exc.status, {"error": str(exc)})
        except Exception as exc:
            LOG.error("Mini App request failed (%s)", type(exc).__name__)
            self.respond(500, {"error": "The print desk had a problem. Please try again."})

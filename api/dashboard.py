"""Password-protected desktop print dashboard API."""

import hashlib
import json
import logging
import os
import sys
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot import PrintBot, TelegramAPI, TelegramError
from dashboard_service import (COOKIE, SESSION_SECONDS, attach_file, authenticate, check_password,
                               current_password_hash, dashboard_state, dashboard_ticket,
                               password_hash, prepare_file, session, update_ticket)
from miniapp_service import AppError
from postgres_storage import PostgresStore

LOG = logging.getLogger('print_bot.dashboard')
_schema_ready = False


class handler(BaseHTTPRequestHandler):
    def respond(self, status, body, cookie=None):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        if cookie is not None:
            self.send_header('Set-Cookie', f'{COOKIE}={cookie}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={SESSION_SECONDS if cookie else 0}')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.run_action()

    def do_POST(self):
        self.run_action()

    def run_action(self):
        store = None
        try:
            body = {}
            if self.command == 'POST':
                origin = self.headers.get('Origin','')
                host = self.headers.get('Host','')
                if origin != f'https://{host}' and not (os.environ.get('DASHBOARD_LOCAL_TEST') == '1' and origin == f'http://{host}'):
                    raise AppError('Open this action from your dashboard.',403)
                if not self.headers.get('Content-Type','').startswith('application/json'):
                    raise AppError('Invalid request.',415)
                try:
                    length = int(self.headers.get('Content-Length','0'))
                    if not 0 < length <= 32000:
                        raise AppError('Request is too large.',413)
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body,dict):
                        raise ValueError()
                except (ValueError, UnicodeDecodeError):
                    raise AppError('Invalid request.') from None
            database = os.environ.get('DATABASE_URL') or os.environ.get('POSTGRES_URL')
            actor = os.environ.get('PRINTER_USER_ID','')
            if not database or not actor.isdigit() or not os.environ.get('DASHBOARD_SESSION_SECRET'):
                raise AppError('Dashboard sign-in is being configured.',503)
            store = PostgresStore(database)
            global _schema_ready
            if not _schema_ready:
                store.initialize()
                _schema_ready = True
            if self.command == 'POST' and body.get('kind') == 'login':
                ip = self.headers.get('X-Forwarded-For','unknown').split(',')[0].strip()
                bucket = hashlib.sha256(ip.encode()).hexdigest()
                if not store.dashboard_login_attempt(bucket,int(time.time())):
                    raise AppError('Too many sign-in attempts. Try again in 15 minutes.',429)
                if not check_password(body.get('password'), current_password_hash(store)):
                    raise AppError('That password is not correct.',401)
                self.respond(200,{'ok':True},session(store))
                return
            authenticate(store,self.headers.get('Cookie',''))
            if self.command == 'GET':
                params = parse_qs(urlparse(self.path).query)
                try:
                    ticket_id = int(params['ticket_id'][0]) if 'ticket_id' in params else None
                    after = int(params.get('after',['0'])[0])
                    if after < 0 or (ticket_id is not None and ticket_id <= 0):
                        raise ValueError()
                except (ValueError,IndexError):
                    raise AppError('Invalid ticket number.') from None
                if ticket_id is not None:
                    row = store.dashboard_ticket(ticket_id)
                    if not row:
                        raise AppError('Ticket not found.',404)
                    result = {'ticket':dashboard_ticket(store,row,history=True)}
                else:
                    result = dashboard_state(store,after)
            else:
                kind = body.get('kind')
                if kind == 'logout':
                    self.respond(200,{'ok':True},'')
                    return
                if kind == 'password':
                    if not check_password(body.get('current_password'),current_password_hash(store)):
                        raise AppError('Your current password is not correct.',403)
                    password = body.get('new_password')
                    if not isinstance(password,str) or not 12 <= len(password) <= 200:
                        raise AppError('Use a password with 12 to 200 characters.')
                    store.set_setting('dashboard_password_hash',password_hash(password))
                    self.respond(200,{'ok':True},session(store))
                    return
                if kind == 'file_grant':
                    result = prepare_file(store,body)
                elif kind == 'attach_file':
                    result = attach_file(store,int(actor),body.get('receipt'))
                elif kind == 'refresh_requesters':
                    rows = store._dq('SELECT DISTINCT t.requester_id FROM tickets t LEFT JOIN requester_profiles r ON r.user_id=t.requester_id WHERE r.user_id IS NULL LIMIT 20').fetchall()
                    telegram = TelegramAPI(os.environ.get('BOT_TOKEN',''))
                    updated = 0
                    for row in rows:
                        try:
                            person = telegram.call('getChat',{'chat_id':row['requester_id']})
                            store.remember_requester(person)
                            updated += 1
                        except TelegramError:
                            pass
                    result = {'updated':updated,'checked':len(rows)}
                elif kind == 'update':
                    token = os.environ.get('BOT_TOKEN','')
                    if not token:
                        raise AppError('The printer service is temporarily unavailable.',503)
                    bot = PrintBot(TelegramAPI(token),store,int(actor),web_app_url=os.environ.get('WEB_APP_URL'))
                    result = update_ticket(bot,store,int(actor),body)
                else:
                    raise AppError('Unknown action.')
            self.respond(200,result)
        except AppError as exc:
            self.respond(exc.status,{'error':str(exc)})
        except Exception as exc:
            LOG.error('Dashboard request failed (%s)',type(exc).__name__)
            self.respond(500,{'error':'The print desk could not load this request. Please try again.'})
        finally:
            if store is not None:
                store.close()

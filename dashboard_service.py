"""Browser dashboard authentication, validation, and private file grants."""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import date

from bot import PrintBot, STATUS, print_desk_today
from miniapp_service import AppError, public_ticket
from storage import ticket_files
from dashboard_storage import revision

COOKIE = '__Host-printdesk'
SESSION_SECONDS = 7 * 86400
PLAN_KEYS = ('plan_status','priority','scheduled_date','printer_type','staff_notes')
EDIT_KEYS = ('size','paper','copies','due_date','destination','purpose','status',
             'estimated_completion','pickup_details','return_reason')


def password_hash(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 600000).hex()
    return f'pbkdf2_sha256$600000${salt}${digest}'


def check_password(password, encoded):
    if not isinstance(password, str) or not 1 <= len(password) <= 200:
        return False
    try:
        algorithm, rounds, salt, digest = encoded.split('$')
        if algorithm != 'pbkdf2_sha256' or int(rounds) != 600000:
            return False
        actual = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), int(rounds)).hex()
        return hmac.compare_digest(actual, digest)
    except (ValueError, AttributeError):
        return False


def current_password_hash(store):
    return store.get_setting('dashboard_password_hash') or os.environ.get('DASHBOARD_PASSWORD_HASH', '')


def sign_claims(claims):
    secret = os.environ.get('DASHBOARD_SESSION_SECRET', '')
    if len(secret) < 32:
        raise AppError('Dashboard sign-in is being configured.', 503)
    payload = base64.urlsafe_b64encode(json.dumps(claims, separators=(',', ':')).encode()).decode().rstrip('=')
    signature = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return payload + '.' + signature


def read_claims(value, purpose):
    try:
        if not isinstance(value, str) or len(value) > 12000:
            raise ValueError()
        payload, signature = value.split('.')
        expected = hmac.new(os.environ['DASHBOARD_SESSION_SECRET'].encode(), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise ValueError()
        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        if claims['purpose'] != purpose or claims['exp'] <= time.time():
            raise ValueError()
        return claims
    except (ValueError, KeyError, TypeError):
        raise AppError('Your session or file link expired. Please sign in again.', 401) from None


def session(store):
    fingerprint = hashlib.sha256(current_password_hash(store).encode()).hexdigest()
    return sign_claims({'purpose':'session','exp':int(time.time())+SESSION_SECONDS,'password':fingerprint})


def authenticate(store, cookie):
    from http.cookies import SimpleCookie
    parsed = SimpleCookie()
    try:
        parsed.load(cookie or '')
        claims = read_claims(parsed[COOKIE].value, 'session')
    except (KeyError, ValueError):
        raise AppError('Sign in to your print desk.', 401) from None
    expected = hashlib.sha256(current_password_hash(store).encode()).hexdigest()
    if not hmac.compare_digest(claims.get('password', ''), expected):
        raise AppError('Sign in again with your current password.', 401)


def file_key(file):
    return hashlib.sha256(file['file_id'].encode()).hexdigest()


def dashboard_ticket(store, row, *, history=False, file_cache=None):
    result = public_ticket(row)
    result['version'] = revision(row)
    for k, default in [('plan_status','queued'),('priority','normal'),('scheduled_date',''),
                       ('printer_type',''),('staff_notes',''),('requester_name',''),('username','')]:
        result[k] = row.get(k) or default
    result['files'] = []
    for index, file in enumerate(ticket_files(row)):
        key = file_key(file)
        cached = file_cache.get((row['id'],key)) if file_cache is not None else store.dashboard_file(row['id'], key)
        size = file.get('file_size')
        result['files'].append({'index':index,'key':key,'file_name':file['file_name'],'file_size':size,
                                'browser_copy': bool(cached),
                                'can_import': size is None or size <= 20 * 1024 * 1024})
    if history:
        result['history'] = store.dashboard_events(row['id'])
    return result


def dashboard_state(store, after=0):
    rows = store.dashboard_tickets(after, 201)
    page = rows[:200]
    cache = store.dashboard_file_map([r['id'] for r in page])
    return {'tickets':[dashboard_ticket(store, r, file_cache=cache) for r in page],
            'next':page[-1]['id'] if len(rows)>200 else None,
            'today':print_desk_today().isoformat(),'statuses':STATUS}


def update_ticket(bot, store, actor_id, payload):
    ticket_id = payload.get('ticket_id')
    if type(ticket_id) is not int or ticket_id < 1:
        raise AppError('Choose a ticket.')
    old = store.dashboard_ticket(ticket_id)
    if not old:
        raise AppError('Ticket not found.', 404)
    if payload.get('version') != revision(old):
        raise AppError('This ticket changed elsewhere. Reload the ticket before saving.', 409)
    changes = {}
    raw = payload.get('fields')
    if not isinstance(raw, dict):
        raise AppError('Check your ticket details.')
    for k in EDIT_KEYS:
        value = raw.get(k, old.get(k))
        if value is None:
            value = ''
        if k == 'copies' and type(value) is int:
            value = str(value)
        if not isinstance(value, str) or len(value) > (500 if k in ('estimated_completion','pickup_details','return_reason') else 300):
            raise AppError(f'Check {k.replace("_", " ")}.')
        value = value.strip()
        try:
            if k == 'due_date':
                if date.fromisoformat(value).isoformat() != value:
                    raise ValueError('Choose a date in YYYY-MM-DD format.')
            elif k in ('size','paper','copies','destination','purpose'):
                if k == 'size' and value == str(old.get(k) or '').strip():
                    pass  # Preserve legacy sizes when only editing the plan or another field.
                else:
                    value = PrintBot.validate(k, value)
            elif k == 'status' and (value not in STATUS or (value in ('printing','printed') and value != old['status'])):
                raise ValueError('Choose a ticket status.')
        except ValueError as exc:
            raise AppError(f'{k.replace("_", " ").capitalize()}: {exc}') from None
        changes[k] = value
    for status, field in [('approved','estimated_completion'),('returned','return_reason'),('ready','pickup_details')]:
        if changes['status'] == status and not changes[field]:
            raise AppError(f'Enter {field.replace("_", " ")} before saving this status.')
    plan = {}
    for k in PLAN_KEYS:
        value = raw.get(k, old.get(k)) or ('queued' if k == 'plan_status' else 'normal' if k == 'priority' else '')
        if not isinstance(value, str) or len(value) > (4000 if k == 'staff_notes' else 150):
            raise AppError(f'Check {k.replace("_", " ")}.')
        plan[k] = value.strip()
    if plan['plan_status'] not in ('queued','scheduled','hold') or plan['priority'] not in ('normal','high','urgent'):
        raise AppError('Choose a valid plan and priority.')
    if plan['scheduled_date']:
        try:
            if date.fromisoformat(plan['scheduled_date']).isoformat() != plan['scheduled_date']:
                raise ValueError()
        except ValueError:
            raise AppError('Choose a valid planned print date.') from None
    if plan['plan_status'] == 'scheduled' and not plan['scheduled_date']:
        raise AppError('Choose a planned print date for a scheduled ticket.')
    try:
        before, updated = store.dashboard_update(ticket_id, actor_id, payload.get('version'), changes, plan)
    except ValueError as exc:
        raise AppError(str(exc), 409) from None
    status = updated['status']
    if status != before['status']:
        detail = updated.get({'approved':'estimated_completion','returned':'return_reason','ready':'pickup_details'}.get(status,''))
        bot.notify_transition(updated, status, detail)
    return {'ticket':dashboard_ticket(store, updated, history=True)}


def prepare_file(store, payload):
    ticket_id, index = payload.get('ticket_id'), payload.get('index')
    if type(ticket_id) is not int or type(index) is not int or index < 0:
        raise AppError('Choose a print file.')
    row = store.get_ticket(ticket_id)
    files = ticket_files(row) if row else []
    if index >= len(files):
        raise AppError('File not found.', 404)
    file = files[index]
    key = file_key(file)
    cached = store.dashboard_file(ticket_id, key)
    operation = payload.get('operation', 'download')
    if operation not in ('download','upload'):
        raise AppError('Invalid file action.')
    if operation == 'download' and not cached and (file.get('file_size') or 0) > 20 * 1024 * 1024:
        raise AppError('Add a browser copy of this original first. Telegram cannot export files above 20 MB to this website.', 422)
    path = cached['blob_path'] if cached and operation == 'download' else f'tickets/{ticket_id}/{key}/{secrets.token_hex(12)}/{file["file_name"].replace("/", "_").replace(chr(92), "_")}'
    claims = {'purpose':'file','exp':int(time.time())+(3600 if operation == 'upload' else 900),'ticket_id':ticket_id,'key':key,
              'path':path,'file_name':file['file_name'],'file_size':file.get('file_size'),
              'operation':operation,'cached':bool(cached),'file_id':file['file_id']}
    return {'grant':sign_claims(claims)}


def attach_file(store, actor_id, receipt):
    claims = read_claims(receipt, 'receipt')
    row = store.get_ticket(claims['ticket_id'])
    if not row or not any(file_key(f) == claims['key'] for f in ticket_files(row)):
        raise AppError('The artwork changed. Reload this ticket.', 409)
    store.dashboard_attach(claims['ticket_id'], claims['key'], claims['path'],
                           claims['file_name'], claims['file_size'], actor_id)
    return {'ticket':dashboard_ticket(store, store.dashboard_ticket(claims['ticket_id']), history=True)}

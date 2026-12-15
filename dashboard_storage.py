"""Shared dashboard persistence for the SQLite and PostgreSQL stores."""

import json
import hashlib
from datetime import datetime, timezone


SCHEMA = """
CREATE TABLE IF NOT EXISTS dashboard_plans (
    ticket_id BIGINT PRIMARY KEY REFERENCES tickets(id),
    plan_status TEXT NOT NULL DEFAULT 'queued',
    priority TEXT NOT NULL DEFAULT 'normal',
    scheduled_date TEXT NOT NULL DEFAULT '',
    printer_type TEXT NOT NULL DEFAULT '',
    staff_notes TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS requester_profiles (
    user_id BIGINT PRIMARY KEY,
    display_name TEXT NOT NULL,
    username TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS dashboard_files (
    ticket_id BIGINT NOT NULL REFERENCES tickets(id),
    file_key TEXT NOT NULL,
    blob_path TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_size BIGINT NOT NULL,
    PRIMARY KEY(ticket_id, file_key)
);
CREATE TABLE IF NOT EXISTS dashboard_login_attempts (
    bucket TEXT PRIMARY KEY,
    attempts INTEGER NOT NULL,
    expires_at BIGINT NOT NULL
);
"""


def revision(row):
    keys = ('id','size','paper','copies','due_date','destination','purpose','status','estimated_completion',
            'pickup_details','return_reason','updated_at','plan_status','priority','scheduled_date',
            'printer_type','staff_notes','files','file_id')
    return hashlib.sha256(json.dumps({k:row.get(k) for k in keys},sort_keys=True).encode()).hexdigest()


class DashboardStore:
    dashboard_postgres = False

    def _dq(self, query, args=()):
        return self.db.execute(query.replace('?', '%s') if self.dashboard_postgres else query, args)

    def _dt(self):
        return self.db.transaction() if self.dashboard_postgres else self.db

    def dashboard_initialize(self):
        if self.dashboard_postgres:
            self.db.execute(SCHEMA)
        else:
            self.db.executescript(SCHEMA)

    def remember_requester(self, sender):
        name = ' '.join(str(sender.get(k) or '') for k in ('first_name', 'last_name')).strip()
        name = name or sender.get('username') or f"Requester {sender['id']}"
        with self._dt():
            self._dq("""INSERT INTO requester_profiles(user_id,display_name,username) VALUES (?,?,?)
                ON CONFLICT(user_id) DO UPDATE SET display_name=excluded.display_name,username=excluded.username""",
                     (sender['id'], name[:150], str(sender.get('username') or '')[:100]))

    def dashboard_tickets(self, after=0, limit=200):
        return [dict(r) for r in self._dq("""SELECT t.*, p.plan_status, p.priority, p.scheduled_date,
            p.printer_type, p.staff_notes, r.display_name AS requester_name, r.username
            FROM tickets t LEFT JOIN dashboard_plans p ON p.ticket_id=t.id
            LEFT JOIN requester_profiles r ON r.user_id=t.requester_id
            WHERE t.id>? ORDER BY t.id LIMIT ?""", (after, limit)).fetchall()]

    def dashboard_ticket(self, ticket_id):
        rows = self.dashboard_tickets(ticket_id - 1, 1)
        return rows[0] if rows and rows[0]['id'] == ticket_id else None

    def dashboard_events(self, ticket_id):
        return [dict(r) for r in self._dq("""SELECT actor_id,event,detail,created_at FROM ticket_events
            WHERE ticket_id=? ORDER BY id DESC""", (ticket_id,)).fetchall()]

    def dashboard_file(self, ticket_id, key):
        row = self._dq('SELECT * FROM dashboard_files WHERE ticket_id=? AND file_key=?', (ticket_id, key)).fetchone()
        return dict(row) if row else None

    def dashboard_file_map(self, ticket_ids):
        if not ticket_ids:
            return {}
        slots = ','.join('?' for _ in ticket_ids)
        rows = self._dq(f'SELECT * FROM dashboard_files WHERE ticket_id IN ({slots})', tuple(ticket_ids)).fetchall()
        return {(r['ticket_id'],r['file_key']):dict(r) for r in rows}

    def dashboard_attach(self, ticket_id, key, path, name, size, actor_id):
        with self._dt():
            self._dq("""INSERT INTO dashboard_files(ticket_id,file_key,blob_path,file_name,file_size) VALUES (?,?,?,?,?)
                ON CONFLICT(ticket_id,file_key) DO UPDATE SET blob_path=excluded.blob_path,
                file_name=excluded.file_name,file_size=excluded.file_size""", (ticket_id, key, path, name, size))
            self._dq("INSERT INTO ticket_events(ticket_id,actor_id,event,detail,created_at) VALUES (?,?,?,?,?)",
                     (ticket_id, actor_id, 'browser_file_added', name,
                      datetime.now(timezone.utc).isoformat(timespec='microseconds')))

    def dashboard_update(self, ticket_id, actor_id, version, changes, plan):
        stamp = datetime.now(timezone.utc).isoformat(timespec='microseconds')
        with self._dt():
            row = self._dq('SELECT * FROM tickets WHERE id=?' + (' FOR UPDATE' if self.dashboard_postgres else ''), (ticket_id,)).fetchone()
            if not row:
                raise ValueError('Ticket not found.')
            before = dict(row)
            if revision(self.dashboard_ticket(ticket_id)) != version:
                raise ValueError('This ticket changed elsewhere. Reload the ticket before saving.')
            allowed = {'size','paper','copies','due_date','destination','purpose','status',
                       'estimated_completion','pickup_details','return_reason'}
            if not set(changes).issubset(allowed):
                raise ValueError('Invalid ticket fields.')
            assignments = ','.join(f'{k}=?' for k in changes)
            self._dq(f'UPDATE tickets SET {assignments},updated_at=? WHERE id=?', (*changes.values(), stamp, ticket_id))
            self._dq("""INSERT INTO dashboard_plans(ticket_id,plan_status,priority,scheduled_date,printer_type,staff_notes)
                VALUES (?,?,?,?,?,?) ON CONFLICT(ticket_id) DO UPDATE SET plan_status=excluded.plan_status,
                priority=excluded.priority,scheduled_date=excluded.scheduled_date,
                printer_type=excluded.printer_type,staff_notes=excluded.staff_notes""",
                     (ticket_id, *(plan[k] for k in ('plan_status','priority','scheduled_date','printer_type','staff_notes'))))
            event = changes['status'] if before['status'] != changes['status'] else 'dashboard_edited'
            detail = json.dumps({'changes': {k: v for k, v in changes.items() if before.get(k) != v}, 'plan': plan})
            self._dq("INSERT INTO ticket_events(ticket_id,actor_id,event,detail,created_at) VALUES (?,?,?,?,?)",
                     (ticket_id, actor_id, event, detail, stamp))
        return before, self.dashboard_ticket(ticket_id)

    def dashboard_login_attempt(self, bucket, now):
        with self._dt():
            self._dq('DELETE FROM dashboard_login_attempts WHERE expires_at<?', (now,))
            row = self._dq("""INSERT INTO dashboard_login_attempts(bucket,attempts,expires_at) VALUES (?,1,?)
                ON CONFLICT(bucket) DO UPDATE SET attempts=dashboard_login_attempts.attempts+1
                RETURNING attempts""", (bucket, now + 900)).fetchone()
            return (row['attempts'] if self.dashboard_postgres else row[0]) <= 10

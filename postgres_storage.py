"""PostgreSQL persistence for Vercel webhook instances."""

import json

import psycopg
from psycopg.rows import dict_row

from storage import FIELDS, build_usage_report, now, ticket_files
from dashboard_storage import DashboardStore


SCHEMA = """
CREATE TABLE IF NOT EXISTS tickets (
    id BIGSERIAL PRIMARY KEY,
    requester_id BIGINT NOT NULL,
    source TEXT,
    file_id TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_size BIGINT,
    files TEXT NOT NULL DEFAULT '[]',
    size TEXT NOT NULL,
    paper TEXT NOT NULL,
    copies INTEGER NOT NULL,
    due_date TEXT NOT NULL,
    destination TEXT NOT NULL,
    purpose TEXT NOT NULL,
    status TEXT NOT NULL,
    return_reason TEXT,
    estimated_completion TEXT,
    pickup_details TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS files TEXT NOT NULL DEFAULT '[]';
CREATE INDEX IF NOT EXISTS tickets_queue ON tickets(status, created_at);
CREATE INDEX IF NOT EXISTS tickets_requester ON tickets(requester_id, created_at);
CREATE TABLE IF NOT EXISTS drafts (
    user_id BIGINT PRIMARY KEY,
    ticket_id BIGINT REFERENCES tickets(id),
    step TEXT NOT NULL,
    source TEXT,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS staff_prompts (
    user_id BIGINT PRIMARY KEY,
    ticket_id BIGINT NOT NULL REFERENCES tickets(id),
    action TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ticket_events (
    id BIGSERIAL PRIMARY KEY,
    ticket_id BIGINT NOT NULL REFERENCES tickets(id),
    actor_id BIGINT NOT NULL,
    event TEXT NOT NULL,
    detail TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS processed_updates (id BIGINT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS requester_sources (
    user_id BIGINT PRIMARY KEY,
    source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class StorageError(Exception):
    """Database error with credentials removed from the user-facing message."""


class PostgresStore(DashboardStore):
    dashboard_postgres = True
    def __init__(self, url):
        if not url:
            raise StorageError("DATABASE_URL is missing")
        try:
            self.db = psycopg.connect(url, row_factory=dict_row, connect_timeout=10,
                                      sslmode="require", autocommit=True, prepare_threshold=None)
        except psycopg.Error:
            raise StorageError("Could not connect to hosted database") from None

    def initialize(self):
        try:
            self.db.execute(SCHEMA)
            self.dashboard_initialize()
        except psycopg.Error:
            raise StorageError("Could not initialize hosted database") from None

    def close(self):
        self.db.close()

    def has_update(self, update_id):
        return self.db.execute("SELECT 1 FROM processed_updates WHERE id=%s", (update_id,)).fetchone() is not None

    def mark_update(self, update_id):
        self.db.execute("INSERT INTO processed_updates(id) VALUES (%s) ON CONFLICT DO NOTHING", (update_id,))

    def get_setting(self, key):
        row = self.db.execute("SELECT value FROM settings WHERE key=%s", (key,)).fetchone()
        return row["value"] if row else None

    def set_setting(self, key, value):
        self.db.execute("""
            INSERT INTO settings(key,value) VALUES (%s,%s)
            ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value
        """, (key, str(value)))

    def set_requester_source(self, user_id, source):
        self.db.execute("""
            INSERT INTO requester_sources(user_id,source) VALUES (%s,%s)
            ON CONFLICT(user_id) DO UPDATE SET source=EXCLUDED.source
        """, (user_id, source))

    def get_requester_source(self, user_id):
        row = self.db.execute("SELECT source FROM requester_sources WHERE user_id=%s", (user_id,)).fetchone()
        return row["source"] if row else None

    def get_draft(self, user_id):
        draft = self.db.execute("SELECT * FROM drafts WHERE user_id=%s", (user_id,)).fetchone()
        if draft:
            draft["data"] = json.loads(draft["data"])
        return draft

    def save_draft(self, user_id, step, data, ticket_id=None, source=None):
        self.db.execute("""
            INSERT INTO drafts(user_id,ticket_id,step,source,data) VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT(user_id) DO UPDATE SET ticket_id=EXCLUDED.ticket_id,
                step=EXCLUDED.step, source=EXCLUDED.source, data=EXCLUDED.data
        """, (user_id, ticket_id, step, source, json.dumps(data)))

    def append_draft_file(self, user_id, file, max_files):
        with self.db.transaction():
            draft = self.db.execute("SELECT * FROM drafts WHERE user_id=%s FOR UPDATE", (user_id,)).fetchone()
            if not draft or draft["step"] != "file":
                raise ValueError("Start a request before sending files.")
            data = json.loads(draft["data"])
            files = ticket_files(data)
            if draft["ticket_id"] and not data.get("upload_started"):
                files = []
            if any(item["file_id"] == file["file_id"] for item in files):
                draft["data"] = data
                return draft
            if len(files) >= max_files:
                raise ValueError(f"A ticket can have up to {max_files} files. Send /new for another ticket.")
            files.append(file)
            data["files"] = files
            data["upload_started"] = True
            data.update(file_id=files[0]["file_id"], file_name=files[0]["file_name"],
                        file_size=files[0].get("file_size"))
            self.db.execute("UPDATE drafts SET data=%s WHERE user_id=%s", (json.dumps(data), user_id))
            draft["data"] = data
            return draft

    def delete_draft(self, user_id):
        self.db.execute("DELETE FROM drafts WHERE user_id=%s", (user_id,))

    def get_ticket(self, ticket_id):
        return self.db.execute("SELECT * FROM tickets WHERE id=%s", (ticket_id,)).fetchone()

    def create_ticket(self, requester_id, source, data):
        timestamp = now()
        with self.db.transaction():
            row = self.db.execute("""
                INSERT INTO tickets(requester_id,source,file_id,file_name,file_size,size,paper,copies,
                    due_date,destination,purpose,files,status,created_at,updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'pending',%s,%s)
                RETURNING id
            """, (requester_id, source, *(data[key] for key in FIELDS),
                  json.dumps(ticket_files(data)), timestamp, timestamp)).fetchone()
            ticket_id = row["id"]
            self.db.execute("INSERT INTO ticket_events(ticket_id,actor_id,event,created_at) VALUES (%s,%s,%s,%s)",
                            (ticket_id, requester_id, "submitted", timestamp))
            self.db.execute("DELETE FROM drafts WHERE user_id=%s", (requester_id,))
        return ticket_id

    def resubmit_ticket(self, ticket_id, requester_id, data):
        with self.db.transaction():
            row = self.db.execute("""
                UPDATE tickets SET file_id=%s,file_name=%s,file_size=%s,size=%s,paper=%s,copies=%s,
                    due_date=%s,destination=%s,purpose=%s,files=%s,status='pending',return_reason=NULL,
                    estimated_completion=NULL,pickup_details=NULL,updated_at=%s
                WHERE id=%s AND requester_id=%s AND status='returned' RETURNING id
            """, (*(data[key] for key in FIELDS), json.dumps(ticket_files(data)), now(), ticket_id, requester_id)).fetchone()
            if not row:
                raise ValueError("Ticket is no longer available for resubmission")
            self.db.execute("INSERT INTO ticket_events(ticket_id,actor_id,event,created_at) VALUES (%s,%s,%s,%s)",
                            (ticket_id, requester_id, "resubmitted", now()))
            self.db.execute("DELETE FROM drafts WHERE user_id=%s", (requester_id,))

    def list_tickets(self, *, requester_id=None, open_only=False, limit=10, offset=0):
        conditions, args = [], []
        if requester_id is not None:
            conditions.append("requester_id=%s")
            args.append(requester_id)
        if open_only:
            conditions.append("status NOT IN ('collected','returned','closed')")
        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        query = f"SELECT * FROM tickets {where} ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 WHEN 'printing' THEN 2 WHEN 'printed' THEN 3 WHEN 'ready' THEN 4 ELSE 5 END, created_at ASC LIMIT %s OFFSET %s"
        return self.db.execute(query, (*args, limit, offset)).fetchall()

    def count_open(self):
        return self.db.execute("SELECT COUNT(*) AS n FROM tickets WHERE status NOT IN ('collected','returned','closed')").fetchone()["n"]

    def usage_report(self, since=None, until=None, desk_tz=None):
        rows = self.db.execute(
            "SELECT id, size, paper, copies, files, file_id, file_name, file_size, status, created_at, updated_at FROM tickets").fetchall()
        return build_usage_report(rows, since, until, desk_tz=desk_tz)

    def close_open_tickets(self, actor_id):
        """Close every open ticket at once and record who did it. Returns how many were closed."""
        timestamp = now()
        with self.db.transaction():
            rows = self.db.execute("UPDATE tickets SET status='closed', updated_at=%s "
                                   "WHERE status NOT IN ('collected','returned','closed') RETURNING id",
                                   (timestamp,)).fetchall()
            for row in rows:
                self.db.execute("INSERT INTO ticket_events(ticket_id,actor_id,event,created_at) VALUES (%s,%s,%s,%s)",
                                (row["id"], actor_id, "closed", timestamp))
        return len(rows)

    def set_staff_prompt(self, user_id, ticket_id, action):
        self.db.execute("""
            INSERT INTO staff_prompts(user_id,ticket_id,action) VALUES (%s,%s,%s)
            ON CONFLICT(user_id) DO UPDATE SET ticket_id=EXCLUDED.ticket_id,action=EXCLUDED.action
        """, (user_id, ticket_id, action))

    def get_staff_prompt(self, user_id):
        return self.db.execute("SELECT * FROM staff_prompts WHERE user_id=%s", (user_id,)).fetchone()

    def delete_staff_prompt(self, user_id):
        self.db.execute("DELETE FROM staff_prompts WHERE user_id=%s", (user_id,))

    def transition(self, ticket_id, actor_id, expected, status, *, detail=None, field=None):
        updates = "status=%s,updated_at=%s"
        values = [status, now()]
        if field:
            if field not in {"return_reason", "estimated_completion", "pickup_details"}:
                raise ValueError("Invalid ticket field")
            updates += f",{field}=%s"
            values.append(detail)
        with self.db.transaction():
            row = self.db.execute(f"UPDATE tickets SET {updates} WHERE id=%s AND status=%s RETURNING id",
                                  (*values, ticket_id, expected)).fetchone()
            if not row:
                raise ValueError("Ticket status changed; reopen it to see current actions")
            self.db.execute("INSERT INTO ticket_events(ticket_id,actor_id,event,detail,created_at) VALUES (%s,%s,%s,%s,%s)",
                            (ticket_id, actor_id, status, detail, now()))
        return self.get_ticket(ticket_id)

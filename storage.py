"""SQLite persistence for print requests and in-progress conversations."""

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dashboard_storage import DashboardStore


FIELDS = ("file_id", "file_name", "file_size", "size", "paper", "copies", "due_date", "destination", "purpose")
PRESET_SIZES = ("18 x 24 in", "24 x 36 in")
STATUS_ORDER = ("pending", "approved", "printing", "printed", "ready", "collected", "returned", "closed")


def ticket_files(record):
    """Read a ticket's file list, including tickets created before group uploads."""
    files = record.get("files")
    if isinstance(files, str):
        try:
            files = json.loads(files)
        except ValueError:
            files = []
    if isinstance(files, list) and files:
        return files
    if record.get("file_id"):
        return [{"file_id": record["file_id"], "file_name": record.get("file_name") or "Artwork",
                 "file_size": record.get("file_size")}]
    return []


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_timestamp(value):
    """Parse a stored ISO timestamp into an aware UTC datetime."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not value:
        return None
    text = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def ticket_prints(ticket):
    """Copies apply to every file on the ticket."""
    files = ticket_files(ticket)
    count = len(files) or (1 if ticket.get("file_id") else 0)
    try:
        copies = int(ticket.get("copies") or 0)
    except (TypeError, ValueError):
        copies = 0
    return copies * count


def size_bucket(size):
    text = " ".join(str(size or "").split()).lower()
    for preset in PRESET_SIZES:
        if text == preset.lower():
            return preset
    return "Custom"


def _in_window(moment, since, until):
    if moment is None:
        return False
    if since and moment < since:
        return False
    if until and moment >= until:
        return False
    return True


def _week_start(moment, desk_tz):
    local = moment.astimezone(desk_tz).date()
    return local - timedelta(days=local.weekday())


def _week_label(day):
    return f"{day.strftime('%b')} {day.day}"


def build_usage_report(tickets, since=None, until=None, *, desk_tz=None):
    """Aggregate ticket volume, collected prints, and paper/size mix for a window."""
    desk_tz = desk_tz or timezone.utc
    since_dt = parse_timestamp(since) if not isinstance(since, datetime) else since
    until_dt = parse_timestamp(until) if not isinstance(until, datetime) else until
    status_counts = {key: 0 for key in STATUS_ORDER}
    collected, closed, submitted = [], [], []
    open_count = 0
    earliest = None
    for ticket in tickets:
        status = ticket.get("status") or "pending"
        status_counts[status] = status_counts.get(status, 0) + 1
        if status not in ("collected", "returned", "closed"):
            open_count += 1
        created = parse_timestamp(ticket.get("created_at"))
        updated = parse_timestamp(ticket.get("updated_at"))
        if created and (earliest is None or created < earliest):
            earliest = created
        if _in_window(created, since_dt, until_dt):
            submitted.append(ticket)
        if status == "collected" and _in_window(updated, since_dt, until_dt):
            collected.append(ticket)
        if status == "closed" and _in_window(updated, since_dt, until_dt):
            closed.append(ticket)

    paper = {}
    sizes = {key: 0 for key in (*PRESET_SIZES, "Custom")}
    prints = 0
    for ticket in collected:
        amount = ticket_prints(ticket)
        prints += amount
        name = str(ticket.get("paper") or "Unspecified").strip() or "Unspecified"
        paper[name] = paper.get(name, 0) + amount
        sizes[size_bucket(ticket.get("size"))] += amount

    weeks = []
    start_moment = since_dt or earliest
    end_moment = until_dt or datetime.now(timezone.utc)
    if start_moment and (submitted or collected or since_dt):
        cursor = _week_start(start_moment, desk_tz)
        last = _week_start(end_moment - timedelta(seconds=1) if until_dt else end_moment, desk_tz)
        buckets = {}
        while cursor <= last:
            buckets[cursor] = {"week": cursor.isoformat(), "label": _week_label(cursor),
                               "submitted": 0, "collected": 0}
            cursor += timedelta(days=7)
        for ticket in submitted:
            created = parse_timestamp(ticket.get("created_at"))
            if created:
                key = _week_start(created, desk_tz)
                if key in buckets:
                    buckets[key]["submitted"] += 1
        for ticket in collected:
            updated = parse_timestamp(ticket.get("updated_at"))
            if updated:
                key = _week_start(updated, desk_tz)
                if key in buckets:
                    buckets[key]["collected"] += 1
        weeks = [buckets[day] for day in sorted(buckets)]

    return {
        "collected": len(collected),
        "prints": prints,
        "open": open_count,
        "closed": len(closed),
        "submitted": len(submitted),
        "paper": [{"paper": name, "prints": amount}
                  for name, amount in sorted(paper.items(), key=lambda item: (-item[1], item[0].lower()))],
        "sizes": [{"size": name, "prints": sizes[name]}
                  for name in (*PRESET_SIZES, "Custom") if sizes[name]],
        "weeks": weeks,
        "statuses": [{"status": name, "count": status_counts.get(name, 0)}
                     for name in STATUS_ORDER if status_counts.get(name, 0)],
    }


class Store(DashboardStore):
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                requester_id INTEGER NOT NULL,
                source TEXT,
                file_id TEXT NOT NULL,
                file_name TEXT NOT NULL,
                file_size INTEGER,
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
            CREATE INDEX IF NOT EXISTS tickets_queue ON tickets(status, created_at);
            CREATE INDEX IF NOT EXISTS tickets_requester ON tickets(requester_id, created_at);
            CREATE TABLE IF NOT EXISTS drafts (
                user_id INTEGER PRIMARY KEY,
                ticket_id INTEGER REFERENCES tickets(id),
                step TEXT NOT NULL,
                source TEXT,
                data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS staff_prompts (
                user_id INTEGER PRIMARY KEY,
                ticket_id INTEGER NOT NULL REFERENCES tickets(id),
                action TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ticket_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL REFERENCES tickets(id),
                actor_id INTEGER NOT NULL,
                event TEXT NOT NULL,
                detail TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS processed_updates (id INTEGER PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS requester_sources (
                user_id INTEGER PRIMARY KEY,
                source TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
        """)
        if "files" not in {row[1] for row in self.db.execute("PRAGMA table_info(tickets)")}:
            self.db.execute("ALTER TABLE tickets ADD COLUMN files TEXT NOT NULL DEFAULT '[]'")
        self.db.commit()
        self.dashboard_initialize()

    @staticmethod
    def row(cursor):
        result = cursor.fetchone()
        return dict(result) if result else None

    def close(self):
        self.db.close()

    def has_update(self, update_id):
        return self.db.execute("SELECT 1 FROM processed_updates WHERE id=?", (update_id,)).fetchone() is not None

    def mark_update(self, update_id):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO processed_updates(id) VALUES (?)", (update_id,))

    def set_requester_source(self, user_id, source):
        with self.db:
            self.db.execute("""
                INSERT INTO requester_sources(user_id,source) VALUES (?,?)
                ON CONFLICT(user_id) DO UPDATE SET source=excluded.source
            """, (user_id, source))

    def get_requester_source(self, user_id):
        row = self.db.execute("SELECT source FROM requester_sources WHERE user_id=?", (user_id,)).fetchone()
        return row[0] if row else None

    def get_setting(self, key):
        row = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_setting(self, key, value):
        with self.db:
            self.db.execute("""
                INSERT INTO settings(key,value) VALUES (?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """, (key, str(value)))

    def get_draft(self, user_id):
        draft = self.row(self.db.execute("SELECT * FROM drafts WHERE user_id=?", (user_id,)))
        if draft:
            draft["data"] = json.loads(draft["data"])
        return draft

    def save_draft(self, user_id, step, data, ticket_id=None, source=None):
        with self.db:
            self.db.execute("""
                INSERT INTO drafts(user_id,ticket_id,step,source,data) VALUES (?,?,?,?,?)
                ON CONFLICT(user_id) DO UPDATE SET ticket_id=excluded.ticket_id,
                    step=excluded.step, source=excluded.source, data=excluded.data
            """, (user_id, ticket_id, step, source, json.dumps(data)))

    def append_draft_file(self, user_id, file, max_files):
        with self.db:
            draft = self.get_draft(user_id)
            if not draft or draft["step"] != "file":
                raise ValueError("Start a request before sending files.")
            data = draft["data"]
            files = ticket_files(data)
            if draft["ticket_id"] and not data.get("upload_started"):
                files = []  # A replacement upload replaces the returned ticket's old artwork.
            if any(item["file_id"] == file["file_id"] for item in files):
                return draft
            if len(files) >= max_files:
                raise ValueError(f"A ticket can have up to {max_files} files. Send /new for another ticket.")
            files.append(file)
            data["files"] = files
            data["upload_started"] = True
            data.update(file_id=files[0]["file_id"], file_name=files[0]["file_name"],
                        file_size=files[0].get("file_size"))
            self.db.execute("UPDATE drafts SET data=? WHERE user_id=?", (json.dumps(data), user_id))
            draft["data"] = data
            return draft

    def delete_draft(self, user_id):
        with self.db:
            self.db.execute("DELETE FROM drafts WHERE user_id=?", (user_id,))

    def get_ticket(self, ticket_id):
        return self.row(self.db.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)))

    def create_ticket(self, requester_id, source, data):
        timestamp = now()
        with self.db:
            cursor = self.db.execute("""
                INSERT INTO tickets(requester_id,source,file_id,file_name,file_size,size,paper,copies,
                    due_date,destination,purpose,files,status,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'pending',?,?)
            """, (requester_id, source, *(data[key] for key in FIELDS),
                  json.dumps(ticket_files(data)), timestamp, timestamp))
            ticket_id = cursor.lastrowid
            self.db.execute("INSERT INTO ticket_events(ticket_id,actor_id,event,created_at) VALUES (?,?,?,?)",
                            (ticket_id, requester_id, "submitted", timestamp))
            self.db.execute("DELETE FROM drafts WHERE user_id=?", (requester_id,))
        return ticket_id

    def resubmit_ticket(self, ticket_id, requester_id, data):
        with self.db:
            cursor = self.db.execute("""
                UPDATE tickets SET file_id=?,file_name=?,file_size=?,size=?,paper=?,copies=?,
                    due_date=?,destination=?,purpose=?,files=?,status='pending',return_reason=NULL,
                    estimated_completion=NULL,pickup_details=NULL,updated_at=?
                WHERE id=? AND requester_id=? AND status='returned'
            """, (*(data[key] for key in FIELDS), json.dumps(ticket_files(data)), now(), ticket_id, requester_id))
            if cursor.rowcount != 1:
                raise ValueError("Ticket is no longer available for resubmission")
            self.db.execute("INSERT INTO ticket_events(ticket_id,actor_id,event,created_at) VALUES (?,?,?,?)",
                            (ticket_id, requester_id, "resubmitted", now()))
            self.db.execute("DELETE FROM drafts WHERE user_id=?", (requester_id,))

    def list_tickets(self, *, requester_id=None, open_only=False, limit=10, offset=0):
        conditions, args = [], []
        if requester_id is not None:
            conditions.append("requester_id=?")
            args.append(requester_id)
        if open_only:
            conditions.append("status NOT IN ('collected','returned','closed')")
        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        query = f"SELECT * FROM tickets {where} ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 WHEN 'printing' THEN 2 WHEN 'printed' THEN 3 WHEN 'ready' THEN 4 ELSE 5 END, created_at ASC LIMIT ? OFFSET ?"
        return [dict(row) for row in self.db.execute(query, (*args, limit, offset)).fetchall()]

    def count_open(self):
        return self.db.execute("SELECT COUNT(*) FROM tickets WHERE status NOT IN ('collected','returned','closed')").fetchone()[0]

    def usage_report(self, since=None, until=None, desk_tz=None):
        rows = [dict(row) for row in self.db.execute(
            "SELECT id, size, paper, copies, files, file_id, file_name, file_size, status, created_at, updated_at FROM tickets")]
        return build_usage_report(rows, since, until, desk_tz=desk_tz)

    def close_open_tickets(self, actor_id):
        """Close every open ticket at once and record who did it. Returns how many were closed."""
        timestamp = now()
        with self.db:
            ids = [row[0] for row in self.db.execute(
                "SELECT id FROM tickets WHERE status NOT IN ('collected','returned','closed')")]
            if ids:
                self.db.execute("UPDATE tickets SET status='closed', updated_at=? "
                                "WHERE status NOT IN ('collected','returned','closed')", (timestamp,))
                self.db.executemany("INSERT INTO ticket_events(ticket_id,actor_id,event,created_at) VALUES (?,?,?,?)",
                                    [(ticket_id, actor_id, "closed", timestamp) for ticket_id in ids])
        return len(ids)

    def set_staff_prompt(self, user_id, ticket_id, action):
        with self.db:
            self.db.execute("""
                INSERT INTO staff_prompts(user_id,ticket_id,action) VALUES (?,?,?)
                ON CONFLICT(user_id) DO UPDATE SET ticket_id=excluded.ticket_id,action=excluded.action
            """, (user_id, ticket_id, action))

    def get_staff_prompt(self, user_id):
        return self.row(self.db.execute("SELECT * FROM staff_prompts WHERE user_id=?", (user_id,)))

    def delete_staff_prompt(self, user_id):
        with self.db:
            self.db.execute("DELETE FROM staff_prompts WHERE user_id=?", (user_id,))

    def transition(self, ticket_id, actor_id, expected, status, *, detail=None, field=None):
        with self.db:
            updates = "status=?,updated_at=?"
            values = [status, now()]
            if field:
                if field not in {"return_reason", "estimated_completion", "pickup_details"}:
                    raise ValueError("Invalid ticket field")
                updates += f",{field}=?"
                values.append(detail)
            cursor = self.db.execute(f"UPDATE tickets SET {updates} WHERE id=? AND status=?",
                                     (*values, ticket_id, expected))
            if cursor.rowcount != 1:
                raise ValueError("Ticket status changed; reopen it to see current actions")
            self.db.execute("INSERT INTO ticket_events(ticket_id,actor_id,event,detail,created_at) VALUES (?,?,?,?,?)",
                            (ticket_id, actor_id, status, detail, now()))
        return self.get_ticket(ticket_id)

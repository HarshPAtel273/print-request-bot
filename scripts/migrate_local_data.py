"""One-time copy of local SQLite state into an empty hosted PostgreSQL database."""

import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from postgres_storage import PostgresStore


TABLES = (
    "tickets", "ticket_events", "drafts", "staff_prompts",
    "processed_updates", "requester_sources", "settings",
)


def main():
    source_path = Path(os.environ.get("DATABASE_PATH", "./data/print_requests.sqlite3"))
    database_url = os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL")
    if not source_path.is_file():
        raise SystemExit("Local SQLite database not found")
    if not database_url:
        raise SystemExit("Hosted DATABASE_URL is missing")
    source = sqlite3.connect(str(source_path))
    source.row_factory = sqlite3.Row
    target = PostgresStore(database_url)
    try:
        target.initialize()
        if target.db.execute("SELECT COUNT(*) AS n FROM tickets").fetchone()["n"]:
            raise SystemExit("Hosted database already has tickets; refusing to merge automatically")
        counts = {}
        with target.db.transaction():
            for table in TABLES:
                rows = source.execute(f"SELECT * FROM {table}").fetchall()
                counts[table] = len(rows)
                if not rows:
                    continue
                columns = rows[0].keys()
                names = ",".join(columns)
                placeholders = ",".join(["%s"] * len(columns))
                statement = f"INSERT INTO {table}({names}) VALUES ({placeholders}) ON CONFLICT DO NOTHING"
                with target.db.cursor() as cursor:
                    cursor.executemany(statement, [tuple(row) for row in rows])
            for table in ("tickets", "ticket_events"):
                if counts[table]:
                    target.db.execute("SELECT setval(pg_get_serial_sequence(%s, 'id'), %s, true)",
                                      (table, source.execute(f"SELECT MAX(id) FROM {table}").fetchone()[0]))
        print("Local data copied to hosted database:")
        for table, count in counts.items():
            print(f"  {table}: {count}")
    finally:
        target.close()
        source.close()


if __name__ == "__main__":
    main()

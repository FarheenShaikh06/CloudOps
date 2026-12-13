from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading


def utcnow():
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        with self.connection() as db:
            # One serialized local writer. DELETE/FULL deliberately avoids the
            # multi-connection WAL checkpoint concerns in older bundled SQLite.
            db.execute("PRAGMA journal_mode=DELETE")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS decisions(id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, actor TEXT NOT NULL,
                    mode TEXT NOT NULL, current INTEGER, desired INTEGER, reason TEXT NOT NULL, inputs TEXT NOT NULL,
                    outcome TEXT NOT NULL, verified_at TEXT);
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL);
                PRAGMA user_version=1;
            """)

    @contextmanager
    def connection(self):
        with self.lock:
            db = sqlite3.connect(self.path, timeout=5)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            try:
                yield db
                db.commit()
            finally:
                db.close()

    def get(self, key, default=None):
        with self.connection() as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.connection() as db:
            db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value, allow_nan=False)))

    def event(self, kind, payload):
        with self.connection() as db:
            return db.execute("INSERT INTO events(created_at,kind,payload) VALUES(?,?,?)", (utcnow(), kind, json.dumps(payload, allow_nan=False))).lastrowid

    def decision(self, actor, mode, current, desired, reason, inputs, outcome="proposed"):
        with self.connection() as db:
            return db.execute("INSERT INTO decisions(created_at,actor,mode,current,desired,reason,inputs,outcome) VALUES(?,?,?,?,?,?,?,?)",
                (utcnow(), actor, mode, current, desired, reason, json.dumps(inputs, allow_nan=False), outcome)).lastrowid

    def finish(self, decision_id, outcome):
        with self.connection() as db:
            db.execute("UPDATE decisions SET outcome=?,verified_at=? WHERE id=?", (outcome, utcnow(), decision_id))

    def history(self, table, limit=100):
        if table not in {"decisions", "events"}:
            raise ValueError("Unknown record table")
        with self.connection() as db:
            rows = [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id DESC LIMIT ?", (min(max(limit, 1), 500),))]
        for row in rows:
            for column in ["inputs", "payload"]:
                if column in row:
                    row[column] = json.loads(row[column])
        return rows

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
            if db.execute("PRAGMA user_version").fetchone()[0] > 3:
                raise RuntimeError("Database schema is newer than this manager")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS decisions(id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, actor TEXT NOT NULL,
                    mode TEXT NOT NULL, current INTEGER, desired INTEGER, reason TEXT NOT NULL, inputs TEXT NOT NULL,
                    outcome TEXT NOT NULL, verified_at TEXT);
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS incidents(id INTEGER PRIMARY KEY, correlation TEXT NOT NULL,
                    status TEXT NOT NULL, data TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS active_incident ON incidents(correlation) WHERE status != 'resolved';
                CREATE TABLE IF NOT EXISTS actions(id INTEGER PRIMARY KEY, created_at TEXT NOT NULL,
                    incident_id INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, outcome TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS testing_jobs(id TEXT PRIMARY KEY, created_at TEXT NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS telemetry_samples(id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, data TEXT NOT NULL);
                PRAGMA user_version=3;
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

    def set_many(self, values):
        """Commit related controller state as one durable activation boundary."""
        with self.connection() as db:
            db.executemany("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                           [(key,json.dumps(value,allow_nan=False)) for key,value in values.items()])

    def event(self, kind, payload):
        with self.connection() as db:
            return db.execute("INSERT INTO events(created_at,kind,payload) VALUES(?,?,?)", (utcnow(), kind, json.dumps(payload, allow_nan=False))).lastrowid

    def critical_alert(self, incident_id, data, payload):
        # Alert marker and event/outbox commit together, preventing a restart
        # between them from emitting a second alert for the same incident.
        data["critical_alert_at"]=utcnow()
        with self.connection() as db:
            db.execute("UPDATE incidents SET data=? WHERE id=?",(json.dumps(data,allow_nan=False),incident_id))
            db.execute("INSERT INTO events(created_at,kind,payload) VALUES(?,?,?)",(utcnow(),"critical_alert",json.dumps(payload,allow_nan=False)))

    def decision(self, actor, mode, current, desired, reason, inputs, outcome="proposed"):
        with self.connection() as db:
            return db.execute("INSERT INTO decisions(created_at,actor,mode,current,desired,reason,inputs,outcome) VALUES(?,?,?,?,?,?,?,?)",
                (utcnow(), actor, mode, current, desired, reason, json.dumps(inputs, allow_nan=False), outcome)).lastrowid

    def finish(self, decision_id, outcome):
        with self.connection() as db:
            db.execute("UPDATE decisions SET outcome=?,verified_at=? WHERE id=?", (outcome, utcnow(), decision_id))

    def history(self, table, limit=100):
        if table not in {"decisions", "events", "incidents", "actions"}:
            raise ValueError("Unknown record table")
        with self.connection() as db:
            rows = [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id DESC LIMIT ?", (min(max(limit, 1), 500),))]
        for row in rows:
            for column in ["inputs", "payload", "data"]:
                if column in row:
                    row[column] = json.loads(row[column])
        return rows

    def incident(self, correlation, data):
        with self.connection() as db:
            row = db.execute("SELECT id FROM incidents WHERE correlation=? AND status!='resolved'", (correlation,)).fetchone()
            if row:
                return row[0], False
            record = db.execute("INSERT INTO incidents(correlation,status,data) VALUES(?,?,?)",
                (correlation, "open", json.dumps(data, allow_nan=False)))
            return record.lastrowid, True

    def update_incident(self, incident_id, data, status="open"):
        with self.connection() as db:
            db.execute("UPDATE incidents SET status=?,data=? WHERE id=?", (status, json.dumps(data, allow_nan=False), incident_id))

    def active_incidents(self):
        with self.connection() as db:
            return [{**dict(r), "data": json.loads(r["data"])} for r in db.execute("SELECT * FROM incidents WHERE status!='resolved' ORDER BY id")]

    def action(self, incident_id, actor, action, outcome, payload):
        with self.connection() as db:
            return db.execute("INSERT INTO actions(created_at,incident_id,actor,action,outcome,payload) VALUES(?,?,?,?,?,?)",
                (utcnow(), incident_id, actor, action, outcome, json.dumps(payload, allow_nan=False))).lastrowid

    def finish_action(self, action_id, outcome, payload):
        with self.connection() as db:
            db.execute("UPDATE actions SET outcome=?,payload=? WHERE id=?", (outcome, json.dumps(payload, allow_nan=False), action_id))

    def prune(self):
        # Keep unresolved incidents and their audit; bound routine poll history.
        with self.connection() as db:
            for table, count in [("decisions", 10000), ("events", 10000)]:
                db.execute(f"DELETE FROM {table} WHERE id NOT IN (SELECT id FROM {table} ORDER BY id DESC LIMIT ?)", (count,))
            db.execute("DELETE FROM incidents WHERE status='resolved' AND id NOT IN (SELECT id FROM incidents ORDER BY id DESC LIMIT 2000)")
            db.execute("DELETE FROM actions WHERE incident_id NOT IN (SELECT id FROM incidents)")
            db.execute("DELETE FROM settings WHERE key LIKE 'pod:%' AND CAST(json_extract(value,'$.last_seen') AS REAL) < ?", (__import__('time').time()-86400,))
            db.execute("DELETE FROM telemetry_samples WHERE id NOT IN (SELECT id FROM telemetry_samples ORDER BY id DESC LIMIT 720)")
            db.execute("DELETE FROM testing_jobs WHERE id NOT IN (SELECT id FROM testing_jobs ORDER BY created_at DESC LIMIT 100)")

    def save_job(self, job):
        with self.connection() as db:
            db.execute("INSERT INTO testing_jobs VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data", (job["id"], job["started_at"], json.dumps(job, allow_nan=False)))

    def jobs(self, limit=50):
        with self.connection() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT data FROM testing_jobs ORDER BY created_at DESC LIMIT ?", (min(limit,100),))]

    def sample(self, data):
        with self.connection() as db:
            db.execute("INSERT INTO telemetry_samples(created_at,data) VALUES(?,?)", (utcnow(), json.dumps(data, allow_nan=False)))

    def samples(self, since):
        with self.connection() as db:
            return [{"at": r[0], **json.loads(r[1])} for r in db.execute("SELECT created_at,data FROM telemetry_samples WHERE created_at>=? ORDER BY id LIMIT 720", (since,))]

    def records(self, table, limit=50, offset=0, filters=None):
        if table not in {"incidents", "actions", "decisions", "events"}:
            raise ValueError("Unknown record table")
        clauses, parameters = [], []
        for key, value in (filters or {}).items():
            column = {"status": "status", "type": "json_extract(data,'$.type')", "severity": "json_extract(data,'$.severity')"}.get(key)
            if table != "incidents" or not column:
                raise ValueError("Unsupported record filter")
            if value:
                clauses.append(column+"=?")
                parameters.append(value)
        where = " WHERE "+" AND ".join(clauses) if clauses else ""
        with self.connection() as db:
            total = db.execute(f"SELECT count(*) FROM {table}"+where, parameters).fetchone()[0]
            rows = [dict(r) for r in db.execute(f"SELECT * FROM {table}"+where+" ORDER BY id DESC LIMIT ? OFFSET ?", (*parameters, limit, offset))]
        for row in rows:
            for key in ("data", "payload", "inputs"):
                if key in row:
                    row[key] = json.loads(row[key])
        return {"items": rows, "total": total, "limit": limit, "offset": offset}

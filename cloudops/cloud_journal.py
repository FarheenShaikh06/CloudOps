"""Optional transactional outbox on the authoritative SQLite database.

SQL triggers capture committed records in the same transaction. Network I/O
never occurs in a controller transaction. Delivery checkpoints and notification
deduplication persist through manager/emulator replacement.
"""
import json
import time

from cloudops.manager.store import utcnow


class CloudJournal:
    def __init__(self, store):
        self.store = store
        with store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS cloud_schema(name TEXT PRIMARY KEY, version INTEGER NOT NULL);
                INSERT OR IGNORE INTO cloud_schema VALUES('outbox',1);
                CREATE TABLE IF NOT EXISTS cloud_outbox(event_id TEXT PRIMARY KEY, kind TEXT NOT NULL,
                    record TEXT NOT NULL, notify INTEGER NOT NULL, created_at TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
                    next_at REAL NOT NULL DEFAULT 0, last_error TEXT, stages TEXT NOT NULL DEFAULT '{}');
                CREATE INDEX IF NOT EXISTS cloud_pending ON cloud_outbox(state,next_at);
                CREATE TABLE IF NOT EXISTS cloud_processed(event_id TEXT PRIMARY KEY, processed_at TEXT NOT NULL, payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS cloud_receipts(message_id TEXT PRIMARY KEY, event_id TEXT,
                    received_at TEXT NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL, error TEXT);
            """)
            if db.execute("SELECT version FROM cloud_schema WHERE name='outbox'").fetchone()[0] != 1:
                raise RuntimeError("Unsupported cloud journal schema")
            fields = {
                "events": "'id',NEW.id,'created_at',NEW.created_at,'kind',NEW.kind,'payload',json(NEW.payload)",
                "incidents": "'id',NEW.id,'correlation',NEW.correlation,'status',NEW.status,'data',json(NEW.data)",
                "actions": "'id',NEW.id,'created_at',NEW.created_at,'incident_id',NEW.incident_id,'actor',NEW.actor,'action',NEW.action,'outcome',NEW.outcome,'payload',json(NEW.payload)",
                "decisions": "'id',NEW.id,'created_at',NEW.created_at,'actor',NEW.actor,'mode',NEW.mode,'current',NEW.current,'desired',NEW.desired,'reason',NEW.reason,'inputs',json(NEW.inputs),'outcome',NEW.outcome,'verified_at',NEW.verified_at",
            }
            rules = [
                ("events", "INSERT", "1", "NEW.id", "CASE WHEN NEW.kind='critical_alert' THEN 1 ELSE 0 END"),
                ("incidents", "INSERT", "1", "NEW.id||':'||NEW.status", "1"),
                ("incidents", "UPDATE", "NEW.status!=OLD.status OR json_extract(NEW.data,'$.severity')!=json_extract(OLD.data,'$.severity') OR json_extract(NEW.data,'$.type')!=json_extract(OLD.data,'$.type')", "NEW.id||':'||NEW.status||':'||json_extract(NEW.data,'$.type')||':'||json_extract(NEW.data,'$.severity')", "0"),
                ("actions", "INSERT", "1", "NEW.id||':'||NEW.outcome", "0"),
                ("actions", "UPDATE", "NEW.outcome!=OLD.outcome", "NEW.id||':'||NEW.outcome", "0"),
                ("decisions", "INSERT", "NEW.actor!='cloudops-observer' AND NEW.outcome!='proposed' AND (NEW.current!=NEW.desired OR NEW.outcome LIKE 'failed%')", "NEW.id||':'||NEW.outcome", "0"),
                ("decisions", "UPDATE", "NEW.outcome!=OLD.outcome", "NEW.id||':'||NEW.outcome", "0"),
            ]
            # Updating our own trigger rules is additive to the core schema.
            # The shared writer lock prevents any source write during replacement.
            db.execute("DROP TRIGGER IF EXISTS cloud_decisions_insert")
            for table, action, condition, identity, notify in rules:
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS cloud_{table}_{action.lower()} AFTER {action} ON {table}
                    WHEN {condition} BEGIN
                    INSERT OR IGNORE INTO cloud_outbox(event_id,kind,record,notify,created_at)
                    VALUES('{table}:'||({identity}),'{table}',json_object({fields[table]}),{notify},strftime('%Y-%m-%dT%H:%M:%fZ','now'));
                    END""")

    def backfill(self):
        """Resume bounded pages of retained history; old records never notify."""
        state=self.store.get('cloud_backfill_v2',{})
        if state.get('done'):return
        with self.store.connection() as db:
            if not state:
                state={'bounds':{t:db.execute('SELECT coalesce(max(id),0) FROM '+t).fetchone()[0] for t in ('incidents','actions','decisions','events')},'cursors':{}}
            for table in ("incidents", "actions", "decisions", "events"):
                cursor=state['cursors'].get(table,0);bound=state['bounds'][table]
                rows=[dict(r) for r in db.execute('SELECT * FROM '+table+' WHERE id>? AND id<=? ORDER BY id LIMIT 100',(cursor,bound))]
                for row in rows:
                    for field in ('data','payload','inputs'):
                        if field in row:row[field]=json.loads(row[field])
                    if table=='decisions' and (row['actor']=='cloudops-observer' or row['current']==row['desired'] and not row['outcome'].startswith('failed')):continue
                    if db.execute('SELECT 1 FROM cloud_outbox WHERE event_id=? OR event_id=? OR event_id LIKE ? LIMIT 1',
                        (f'history:{table}:{row["id"]}',f'{table}:{row["id"]}',f'{table}:{row["id"]}:%')).fetchone():continue
                    self._enqueue(db, f"history:{table}:{row['id']}",table,row,False)
                state['cursors'][table]=rows[-1]['id'] if rows else bound
            state['done']=all(state['cursors'].get(t,0)>=bound for t,bound in state['bounds'].items())
            db.execute("INSERT INTO settings VALUES('cloud_backfill_v2',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(json.dumps(state),))

    @staticmethod
    def _enqueue(db, event_id, kind, record, notify):
        db.execute("INSERT OR IGNORE INTO cloud_outbox(event_id,kind,record,notify,created_at) VALUES(?,?,?,?,?)",
            (event_id,kind,json.dumps(record,allow_nan=False),int(notify),utcnow()))

    def enqueue(self,event_id,kind,record,notify=False):
        if kind not in {"incidents","actions","events","decisions","backups","benchmarks"}:
            raise ValueError("Unsupported archive category")
        with self.store.connection() as db:
            self._enqueue(db,event_id,kind,record,notify)

    def pending(self,limit=12):
        with self.store.connection() as db:
            return [{**dict(r),"record":json.loads(r["record"]),"stages":json.loads(r["stages"])} for r in db.execute(
                "SELECT * FROM cloud_outbox WHERE state='pending' AND next_at<=? ORDER BY notify DESC,created_at LIMIT ?",(time.time(),limit))]

    def checkpoint(self,event_id,stages,done=False):
        with self.store.connection() as db:
            db.execute("UPDATE cloud_outbox SET stages=?,state=?,last_error=NULL WHERE event_id=?",
                (json.dumps(stages),"delivered" if done else "pending",event_id))

    def failure(self,event_id,error):
        with self.store.connection() as db:
            row=db.execute("SELECT attempts FROM cloud_outbox WHERE event_id=?",(event_id,)).fetchone()
            attempts=row[0]+1
            db.execute("UPDATE cloud_outbox SET attempts=?,next_at=?,state=?,last_error=? WHERE event_id=?",
                (attempts,time.time()+min(60,2**attempts),"failed" if attempts>=8 else "pending",str(error)[:500],event_id))

    def processed(self,event_id,payload):
        with self.store.connection() as db:
            known=db.execute("SELECT notify,kind,record FROM cloud_outbox WHERE event_id=?",(event_id,)).fetchone()
            if not known or not known[0]:
                raise ValueError("Unknown/non-notification event; remediation is never dispatched from SQS")
            if payload.get("kind") != known[1] or payload.get("record") != json.loads(known[2]):
                raise ValueError("Notification content does not match its authoritative record")
            inserted=db.execute("INSERT OR IGNORE INTO cloud_processed VALUES(?,?,?)",(event_id,utcnow(),json.dumps(payload))).rowcount
            return bool(inserted)

    def receipt(self,message_id,event_id,state,attempts,error=None):
        with self.store.connection() as db:
            db.execute("INSERT INTO cloud_receipts VALUES(?,?,?,?,?,?) ON CONFLICT(message_id) DO UPDATE SET state=excluded.state,attempts=excluded.attempts,error=excluded.error",
                (message_id,event_id,utcnow(),state,attempts,error))

    def retry_failed(self):
        with self.store.connection() as db:
            return db.execute("UPDATE cloud_outbox SET state='pending',attempts=0,next_at=0 WHERE event_id IN (SELECT event_id FROM cloud_outbox WHERE state='failed' LIMIT 100)").rowcount

    def prune(self):
        from datetime import datetime,timedelta,timezone
        cutoff=(datetime.now(timezone.utc)-timedelta(days=7)).isoformat()
        with self.store.connection() as db:
            # Retain notification identities for the full configured SQS lifetime.
            # Never discard pending/exhausted deliveries to make counts look clean.
            db.execute("DELETE FROM cloud_processed WHERE processed_at<?",(cutoff,))
            db.execute("DELETE FROM cloud_receipts WHERE received_at<?",(cutoff,))
            db.execute("DELETE FROM cloud_outbox WHERE state='delivered' AND (notify=0 OR created_at<?) AND event_id NOT IN (SELECT event_id FROM cloud_outbox ORDER BY created_at DESC LIMIT 2000)",(cutoff,))

    def status(self):
        with self.store.connection() as db:
            return {"outbox":{r[0]:r[1] for r in db.execute("SELECT state,count(*) FROM cloud_outbox GROUP BY state")},
                "backfill":self.store.get('cloud_backfill_v2',{}),
                "processed":db.execute("SELECT count(*) FROM cloud_processed").fetchone()[0],
                "receipts":[dict(r) for r in db.execute("SELECT * FROM cloud_receipts ORDER BY received_at DESC LIMIT 20")],
                "notifications":[{**dict(r),"stages":json.loads(r["stages"])} for r in db.execute("SELECT event_id,created_at,stages FROM cloud_outbox WHERE json_extract(stages,'$.sns') IS NOT NULL ORDER BY created_at DESC LIMIT 20")],
                "failed":[dict(r) for r in db.execute("SELECT event_id,attempts,last_error FROM cloud_outbox WHERE state='failed' ORDER BY created_at DESC LIMIT 20")]}

"""Optional SQLite staging for closed JSONL incidents. Never deletes source data."""
from datetime import datetime
import json
import sqlite3
from uuid import uuid4


class LocalJobs:
    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level="IMMEDIATE")
        self.db.execute("""CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, payload TEXT NOT NULL, due REAL NOT NULL,
            token TEXT, attempts INTEGER DEFAULT 0, result TEXT)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS ready ON jobs(due) WHERE result IS NULL")

    def ingest(self, lines, now):
        latest = {}
        for line in lines:
            row = json.loads(line)
            key = row["incident_id"]
            if not isinstance(key,str) or not key:
                raise ValueError("invalid incident")
            dt = datetime.fromisoformat(row["last_seen_at"].replace("Z","+00:00"))
            window = row["window_seconds"]
            if not dt.tzinfo or type(window) not in (float,int) or not 1 <= window <= 300:
                raise ValueError("invalid window")
            due = dt.timestamp() + window
            if key not in latest or latest[key][0] <= due:
                latest[key] = due, json.dumps(row,sort_keys=True)
        with self.db:
            for key,(due,payload) in latest.items():
                if due <= now:
                    self.db.execute("INSERT OR IGNORE INTO jobs(id,payload,due) VALUES(?,?,?)",
                                    (key,payload,due))
                    saved, = self.db.execute("SELECT payload FROM jobs WHERE id=?",(key,)).fetchone()
                    if saved != payload:
                        raise ValueError("closed incident changed")

    def claim(self, now, lease=60):
        if not 1 <= lease <= 300:
            raise ValueError("lease")
        token = uuid4().hex
        with self.db:
            row = self.db.execute("""UPDATE jobs SET token=?,due=?,attempts=attempts+1
                WHERE id=(SELECT id FROM jobs WHERE result IS NULL AND due<=?
                          ORDER BY due,id LIMIT 1) RETURNING payload""",
                                  (token,now+lease,now)).fetchone()
        return (token,json.loads(row[0])) if row else None

    def finish(self, token, now, result=None):
        with self.db:
            update = self.db.execute("""UPDATE jobs SET result=?,token=NULL,
                 due=?+min(300,1 << min(attempts,9))
                 WHERE token=? AND due>? AND result IS NULL""",
                 (json.dumps(result,allow_nan=False) if result is not None else None,
                  now,token,now))
            if update.rowcount != 1:
                raise ValueError("stale lease")

    def completed(self):
        for key, result in self.db.execute("SELECT id,result FROM jobs WHERE result IS NOT NULL"):
            yield key, json.loads(result)

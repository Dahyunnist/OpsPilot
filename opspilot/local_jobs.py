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

    def run_once(self, resolver, clock):
        """One rules-only attempt. Requeue on missing or partial observations."""
        claimed = self.claim(clock())
        if not claimed:
            return "idle"
        token, envelope = claimed
        key = envelope["incident_id"]
        try:
            report = resolver(envelope)
            states = report["source_status"]
            if (report["incident_id"] != key or
                    set(states) != {"logs","metrics","deployments","traces"} or
                    not set(states.values()) <= {"ok","empty"}):
                raise ValueError("incomplete evidence")
            result = dict(incident_id=key, status=report["status"], mode="rules",
                          root_causes=report["root_causes"], model_calls=0,
                          source_status=states)
        except Exception:
            self.finish(token,clock())
            return "retry"
        self.finish(token,clock(),result)
        return "completed"


def main(argv=None):
    import argparse
    from pathlib import Path
    from time import time
    p = argparse.ArgumentParser()
    p.add_argument("--db", type=Path, required=True)
    operation = p.add_mutually_exclusive_group(required=True)
    operation.add_argument("--import-closed",type=Path)
    operation.add_argument("--lab-once",action="store_true")
    operation.add_argument("--export",type=Path)
    args = p.parse_args(argv)
    if args.db.suffix != ".sqlite3":
        p.error("use a dedicated .sqlite3 file")
    jobs = LocalJobs(args.db)
    try:
        if args.import_closed:
            with args.import_closed.open(encoding="utf8") as stream:
                jobs.ingest(stream,time())
        elif args.export:
            with args.export.open("x",encoding="utf8") as out:
                for key,result in jobs.completed():
                    out.write(json.dumps(result,allow_nan=False)+"\n")
        else:
            from .alert_webhook import resolve_live_envelope
            status = jobs.run_once(resolve_live_envelope,time)
            print(status)
            return int(status == "retry")
        return 0
    finally:
        jobs.db.close()


if __name__ == "__main__":
    raise SystemExit(main())

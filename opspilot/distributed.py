"""Optional psycopg3, redis-py and kafka-python clients supplied by deployment."""
import json
import uuid

DDL = """
CREATE TABLE IF NOT EXISTS pilot_jobs (
 id uuid PRIMARY KEY, chain text NOT NULL, alerts jsonb NOT NULL,
 due timestamptz NOT NULL, state text NOT NULL DEFAULT 'waiting',
 lease timestamptz, result jsonb
);
CREATE UNIQUE INDEX IF NOT EXISTS pilot_waiting ON pilot_jobs(chain) WHERE state='waiting';
"""


class Scheduler:
    def __init__(self, db, redis, producer, topic="pilot.jobs"):
        self.db, self.redis, self.producer, self.topic = db, redis, producer, topic

    def enqueue(self, envelope):
        chain = envelope["incident_key"]
        with self.redis.lock("pilot:" + chain, timeout=15, blocking_timeout=3), self.db.transaction():
            self.db.execute("""UPDATE pilot_jobs SET state='ready'
                WHERE chain=%s AND state='waiting' AND due<=now()""", (chain,))
            self.db.execute("""INSERT INTO pilot_jobs(id,chain,alerts,due)
                VALUES (%s,%s,%s::jsonb,now()+interval '60 seconds')
                ON CONFLICT(chain) WHERE state='waiting' DO UPDATE SET
                alerts=pilot_jobs.alerts || excluded.alerts,due=excluded.due""",
                (uuid.uuid4(), chain, json.dumps({envelope["incident_id"]:envelope})))

    def publish_one(self):
        with self.db.transaction():
            row = self.db.execute("""SELECT id FROM pilot_jobs
                WHERE (state IN ('ready','waiting') AND due<=now())
                   OR (state='sent' AND lease<=now())
                ORDER BY due LIMIT 1 FOR UPDATE SKIP LOCKED""").fetchone()
            if not row:
                return False
            key = str(row[0]).encode()
            self.producer.send(self.topic, key=key, value=key).get(timeout=5)
            self.db.execute("""UPDATE pilot_jobs SET state='sent',lease=now()+interval '5 minutes'
                WHERE id=%s""", row)
            return True

    def process(self, message, investigate):
        job = uuid.UUID(message.value.decode())
        with self.db.transaction():
            row = self.db.execute("""SELECT alerts FROM pilot_jobs
                WHERE id=%s AND state='sent' FOR UPDATE""", (job,)).fetchone()
            if not row:
                return False
            result = investigate(list(row[0].values()))
            if not result or result.get("error"):
                raise ValueError("retry investigation")
            self.db.execute("UPDATE pilot_jobs SET result=%s::jsonb,state='done' WHERE id=%s",
                            (json.dumps(result), job))
            return True

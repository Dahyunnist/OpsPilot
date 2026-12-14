"""Read-only export adapters. Raw payloads stay on the adapter side."""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from .sources import Snapshot, TOOLS, collect
from .telemetry import LabTelemetry


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class Incident:
    service: str
    start: str
    end: str
    revision: str


@dataclass(frozen=True)
class EvidenceQuery:
    incident: Incident
    source: str
    limit: int = 30

    def fingerprint(self, config):
        i = self.incident
        lo, hi, _ = LabTelemetry._bounds(i.start, i.end, self.limit)
        if (not i.revision or self.limit > 30 or i.service not in config["topology"]
                or self.source not in TOOLS or self.source not in config.get("sources", TOOLS)):
            raise ValueError("scope")
        return digest([config, i.revision, i.service, lo.timestamp(), hi.timestamp(),
                       self.source, self.limit])


@dataclass(frozen=True)
class EvidenceRecord:
    record_id: str
    query: EvidenceQuery
    collected_at: str
    sha256: str
    summary: dict
    completeness: str


def exports(prom, jaeger, logs=(), deployments=()):
    """Prometheus matrix and Jaeger query API; logs/deployments use normalized rows."""
    if (prom.get("status","success") != "success" or prom.get("warnings")
            or prom["data"].get("resultType","matrix") != "matrix" or jaeger.get("errors")):
        raise ValueError("partial export")
    for series in prom["data"]["result"]:
        labels = series["metric"]
        for ts, value in series["values"]:
            if not math.isfinite(float(value)):
                raise ValueError("nonfinite sample")
            yield dict(record_id=digest([labels, ts]), service=labels["service"],
                       source="metrics", timestamp=datetime.fromtimestamp(ts, timezone.utc).isoformat(),
                       attributes=dict(name=labels["__name__"], value=float(value)))
    for trace in jaeger["data"]:
        for span in trace["spans"]:
            yield dict(record_id=digest([trace["traceID"], span["spanID"]]),
                       service=trace["processes"][span["processID"]]["serviceName"],
                       timestamp=datetime.fromtimestamp(span["startTime"]/1e6, timezone.utc).isoformat(),
                       source="traces", trace_id=trace["traceID"], span_id=span["spanID"],
                       attributes=dict(operation=span["operationName"], duration_us=span["duration"]))
    for name, rows in (("logs", logs), ("deployments", deployments)):
        for row in rows:
            if row["source"] != name:
                raise ValueError("wrong source")
            yield row


def observe(provider, config, q):
    q.fingerprint(config)
    i = q.incident
    try:
        raw = list(provider.query(q.source, i.start, i.end, 100))
        if len(raw) > 100 or any(r["source"] != q.source for r in raw):
            raise ValueError("adapter contract")
        facts = collect(Snapshot(raw), config, i.service, q.source, i.start, i.end, q.limit)
        metadata = {r["record_id"]: r for r in raw}
        if len(metadata) != len(raw):
            raise ValueError("duplicate")
        status = "empty" if not facts else "ok"
        if len(raw) == 100 or len(facts) == q.limit:
            status = "possibly_truncated"
        now = datetime.now(timezone.utc).isoformat()
        records = {}
        for key, fact in facts.items():
            row = metadata[key]
            for field in ("trace_id", "span_id", "version"):
                value = row.get(field, row["attributes"].get(field))
                if isinstance(value, str) and len(value) <= 128:
                    fact[field] = value
            records[key] = EvidenceRecord(key, q, now, digest(row), fact, status)
        return status, records
    except Exception:
        return "error", {}

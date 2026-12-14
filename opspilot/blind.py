"""Offline OTLP JSON exports and prediction-first paired evaluation."""
import hashlib
import json
from datetime import datetime, timezone
from time import perf_counter
from .autonomous import investigate
from .sources import Snapshot


def otlp(export):
    for kind, items, source in (("Logs", "logRecords", "logs"), ("Spans", "spans", "traces")):
        for resource in export.get("resource" + kind, []):
            service = next(a["value"]["stringValue"] for a in resource["resource"]["attributes"]
                           if a["key"] == "service.name")
            for scope in resource["scope" + kind]:
                for row in scope[items]:
                    stamp = int(row.get("startTimeUnixNano", row.get("timeUnixNano")))
                    attrs = {a["key"]: a["value"].get("stringValue") for a in row.get("attributes", [])}
                    if kind == "Spans":
                        attrs.update(operation=row["name"], duration_ms=(int(row["endTimeUnixNano"])-stamp)/1e6)
                    digest = hashlib.sha256(json.dumps([service, source, row], sort_keys=True).encode()).hexdigest()
                    yield dict(service=service, source=source, record_id=digest, attributes=attrs,
                               timestamp=datetime.fromtimestamp(stamp/1e9, timezone.utc).isoformat())


def predict(cases, config, arms):
    results = {}
    for key, case in cases.items():
        digest = hashlib.sha256(json.dumps(case, sort_keys=True).encode()).hexdigest()
        results[key] = {}
        for arm, factory in arms.items():
            start = perf_counter()
            report = investigate(Snapshot(case["records"]), config, case["service"],
                                 case["start"], case["end"], factory())
            results[key][arm] = dict(sha256=digest, confirmed=report["confirmed"],
                                     error=report.get("error"), ms=(perf_counter()-start)*1000)
    return results


def score(results, gold):
    if not results or results.keys() != gold.keys():
        raise ValueError("case mismatch")
    scores = {}
    for key, rows in results.items():
        if set(rows) != {"rules", "single", "multi"} or any(
                row["sha256"] != gold[key]["sha256"] for row in rows.values()):
            raise ValueError("unpaired inputs")
        for arm, row in rows.items():
            s = scores.setdefault(arm, dict(exact=0, failed=0, abstained=0, count=0, latency=[]))
            s["count"] += 1
            s["latency"].append(row["ms"])
            if row["error"]:
                s["failed"] += 1
                continue
            s["abstained"] += not row["confirmed"]
            s["exact"] += set(row["confirmed"]) == set(gold[key]["causes"])
    return scores

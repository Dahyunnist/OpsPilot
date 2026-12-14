"""Read-only normalized telemetry for profile-based investigations."""
import json
from pathlib import Path
from typing import Protocol
from .telemetry import LabTelemetry, _instant

TOOLS = ("metrics", "logs", "traces", "deployments")


class Telemetry(Protocol):
    def query(self, source: str, start: str, end: str, limit: int) -> list[dict]: ...


class LabSource:
    def __init__(self, lab=None):
        self.lab = lab or LabTelemetry()

    def query(self, source, start, end, limit):
        if source not in TOOLS:
            raise ValueError("unknown source")
        result = getattr(self.lab, source)(start, end, limit)
        if result.get("warnings") or result.get("failed_services"):
            raise ValueError("partial telemetry")
        return result["records"]


class Snapshot:
    def __init__(self, records):
        self.records = records

    def query(self, source, start, end, limit):
        return [r for r in self.records if r["source"] == source
                and _instant(start) <= _instant(r["timestamp"]) < _instant(end)][:limit]


def profile(path):
    config = json.loads(Path(path).read_text(encoding="utf8"))
    for service, edges in config["topology"].items():
        if not service or not isinstance(edges, list) or set(edges) - config["topology"].keys():
            raise ValueError("invalid topology")
    for signals in [*config["faults"].values(), *config.get("alternatives", {}).values()]:
        if len(signals) < 2 or set(signals) - set(TOOLS):
            raise ValueError("fault requires independent sources")
        for signal in signals.values():
            if signal["op"] not in ("eq", "gte") or not signal["field"]:
                raise ValueError("invalid signal")
    return config


def collect(provider, config, target, tool, start, end, limit=30):
    lo, hi, limit = LabTelemetry._bounds(start, end, limit)
    if tool not in TOOLS:
        raise ValueError("unknown tool")
    allowed = {target, *config["topology"][target]}
    facts = {}
    for row in provider.query(tool, start, end, 100 if tool == "metrics" else limit):
        key = row["record_id"]
        if not isinstance(key, str) or not key or key in facts or row["source"] != tool:
            raise ValueError("invalid evidence identity")
        if row["service"] not in allowed or not lo <= _instant(row["timestamp"]) < hi:
            continue
        if tool == "metrics" and config.get("metric_names") and row["attributes"].get("name") not in config["metric_names"]:
            continue
        attrs = {k: v for k, v in row["attributes"].items()
                 if k in config["fields"] and type(v) in (str, float, int, bool)
                 and len(str(v)) <= 160}
        if tool == "traces" and "duration_ms" in config["fields"] and "duration_ms" not in attrs:
            micros = row["attributes"].get("duration_us")
            if type(micros) in (float, int) and 0 <= micros < float("inf"):
                attrs["duration_ms"] = micros / 1000
        facts[key] = dict(source=tool, service=row["service"], timestamp=row["timestamp"],
                          attributes=attrs)
        if len(facts) >= limit:
            break
    if tool == "metrics":
        previous = {}
        for fact in sorted(facts.values(), key=lambda item: _instant(item["timestamp"])):
            attrs = fact["attributes"]
            name = attrs.get("name")
            if name not in config.get("counter_metrics", []):
                continue
            key = (fact["service"], name, attrs.get("version"))
            value = float(attrs["value"])
            if key in previous and value >= previous[key]:
                attrs["delta"] = value - previous[key]
            previous[key] = value
    return facts

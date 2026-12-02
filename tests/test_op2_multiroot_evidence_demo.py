from __future__ import annotations

import hashlib
import json

from opspilot.live_investigation import investigate_live


START = "2026-12-02T09:00:00Z"
END = "2026-12-02T09:10:00Z"


class SyntheticTelemetry:
    def __init__(self, results: dict[str, dict]) -> None:
        self.results = results

    def __getattr__(self, source: str):
        if source not in {"metrics", "logs", "traces", "deployments"}:
            raise AttributeError(source)
        return lambda *_args: self.results[source]


def _record(source: str, record_id: str, timestamp: str, *, service: str | None = None,
            trace_id: str | None = None, attributes: dict | None = None,
            raw: dict | None = None) -> dict:
    return {"source": source, "record_id": record_id, "timestamp": timestamp,
        "service": service, "trace_id": trace_id, "attributes": attributes or {}, "raw": raw or {}}


def _fixture() -> dict[str, dict]:
    trace_id = "synthetic-trace-001"
    metrics = [
        _record("metrics", "errors-before", "2026-12-02T09:01:00Z", service="orders",
            attributes={"name": "opspilot_http_errors_total", "version": "v2", "value": 1}),
        _record("metrics", "errors-after", "2026-12-02T09:05:00Z", service="orders",
            attributes={"name": "opspilot_http_errors_total", "version": "v2", "value": 3}),
        _record("metrics", "duration-before", "2026-12-02T09:01:00Z", service="orders",
            attributes={"name": "opspilot_http_duration_ms_sum", "version": "v2", "value": 0}),
        _record("metrics", "duration-after", "2026-12-02T09:05:00Z", service="orders",
            attributes={"name": "opspilot_http_duration_ms_sum", "version": "v2", "value": 1500}),
    ]
    logs = [_record("logs", "pool-log", "2026-12-02T09:04:00Z", service="orders",
        trace_id=trace_id, raw={"severity": "error", "message": "database sessions remain occupied"})]
    traces = [
        _record("traces", "orders-span", "2026-12-02T09:04:00Z", service="orders",
            trace_id=trace_id, attributes={"operation": "orders/orders", "span_id": "synthetic-root"}),
        _record("traces", "postgres-span", "2026-12-02T09:04:01Z", service="postgres",
            trace_id=trace_id, attributes={"operation": "postgres.query", "duration_us": 1_500_000,
                "span_id": "synthetic-query", "parent_span_id": "synthetic-root"}),
    ]
    return {"metrics": {"records": metrics}, "logs": {"records": logs},
        "traces": {"records": traces}, "deployments": {"records": []}}


def test_synthetic_multiroot_demo_has_independent_metric_log_and_jaeger_evidence():
    fixture = _fixture()
    serialized = json.dumps(fixture, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    source_sha256 = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    report = investigate_live(START, END, telemetry=SyntheticTelemetry(fixture))

    assert source_sha256 == "4887c7dbdb533212aa7e5253ed98470cceaf5e8ccbbbf7835a3438bd2f372527"
    assert report["status"] == "concluded"
    assert report["confidence"] == "high"
    assert len(report["root_causes"]) == 2
    claimed = [row for row in report["hypotheses"] if row["confidence"] == "high"]
    assert len(claimed) == 2
    assert all(len(row["independent_sources"]) >= 2 and len(row["support"]) >= 2 for row in claimed)
    assert report["source_status"] == {"metrics": "ok", "logs": "ok", "traces": "ok", "deployments": "empty"}
    assert len(fixture["traces"]["records"]) == 2
    assert fixture["traces"]["records"][1]["attributes"]["operation"] == "postgres.query"
    assert fixture["traces"]["records"][1]["attributes"]["parent_span_id"] == "synthetic-root"

from dataclasses import replace
import pytest
from opspilot.sources import Snapshot, profile
from opspilot.evidence import Incident, EvidenceQuery, exports, observe

C = profile("profiles/dispatch-v2.json")
I = Incident("dispatch", "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z", "r1")
PROM = {"data":{"result":[{"metric":{"service":"broker","__name__":"queue_depth"},
                          "values":[[1767225600, "81"]]}]}}
JAEGER = {"data":[{"traceID":"t","processes":{"p":{"serviceName":"broker"}},
                   "spans":[dict(processID="p", spanID="s", operationName="publish",
                                 startTime=1767225600000000, duration=600000)]}]}
ROWS = list(exports(PROM, JAEGER, [
    dict(record_id=str(n), service="broker", source="logs", timestamp=I.start,
         attributes=dict(error_type=v, body="PRIVATE"))
    for n,v in enumerate(["Backpressure","PublishTimeout"])]))


def test_adapter():
    q = EvidenceQuery(I, "traces")
    status, records = observe(Snapshot(ROWS), C, q)
    r = next(iter(records.values()))
    assert status == "ok" and r.summary["span_id"] == "s"
    assert r.summary["attributes"]["duration_ms"] == 600
    assert observe(Snapshot([]), C, q)[0] == "empty"
    assert observe(None, C, q)[0] == "error"
    assert observe(Snapshot(ROWS), C, replace(q, limit=1))[0] == "possibly_truncated"
    assert q.fingerprint(C) != replace(q, incident=replace(I, revision="r2")).fingerprint(C)
    with pytest.raises(ValueError):
        observe(None, C, EvidenceQuery(replace(I, service="other"), "logs"))
    assert "PRIVATE" not in str(observe(Snapshot(ROWS), C, EvidenceQuery(I,"logs")))

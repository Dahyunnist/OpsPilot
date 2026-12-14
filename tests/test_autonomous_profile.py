import json
from unittest.mock import Mock
import pytest
from opspilot.sources import profile, Snapshot
from opspilot.autonomous import investigate
from opspilot.blind import predict, score, otlp

START, END = "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z"
CONFIG = profile("profiles/lab.json")
ROWS = [dict(record_id=str(i), service="orders", timestamp=START, source=s, attributes=a)
        for i, (s, a) in enumerate([
            ("logs", dict(error_type="SlowQuery")), ("traces", dict(operation="postgres.query", duration_ms=1200)),
            ("logs", dict(error_type="PoolTimeout")), ("metrics", dict(name="db_pool_utilization", value="1"))])]


def reviewer(ids):
    model = Mock()
    model.complete.side_effect = [{"data": d} for d in [
        dict(action="query", tool="logs", hypothesis="pool"),
        dict(action="query", tool="traces", hypothesis="slow"),
        dict(action="finish", causes={"orders/slow_sql": ids})]]
    return model


def test_blind_revision():
    model = reviewer(["0", "1"])
    result = investigate(Snapshot(ROWS), CONFIG, "orders", START, END, [model])
    assert set(result["confirmed"]) == {"orders/slow_sql"}
    assert len(result["rules"]) == 2
    ctx = json.loads(model.complete.call_args_list[1].args[1])
    assert "rules" not in ctx and set(ctx["facts"]) == {"0", "2"}


def test_bad_reference():
    assert investigate(Snapshot(ROWS), CONFIG, "orders", START, END,
                       [reviewer(["0", "9"])])["status"] == "abstain"


def test_paired():
    cases = {k: dict(records=v, service="orders", start=START, end=END)
             for k, v in [("compound", ROWS), ("unknown", [dict(ROWS[0], attributes={"error_type":"new"})])]}
    results = predict(cases, CONFIG, {"rules":list, "single":lambda:[reviewer(["0","1"])],
                                      "multi":lambda:[reviewer(["0","1"]), reviewer(["0","1"])]})
    gold = {k:dict(sha256=v["rules"]["sha256"], causes=[] if k=="unknown" else
                   ["orders/slow_sql","orders/pool_pressure"]) for k,v in results.items()}
    assert score(results, gold)["rules"]["exact"] == 2
    results["compound"]["single"]["sha256"] = "bad"
    with pytest.raises(ValueError):
        score(results, gold)


def test_otlp():
    export = {"resourceSpans":[{"resource":{"attributes":[{"key":"service.name","value":{"stringValue":"checkout"}}]},
              "scopeSpans":[{"spans":[dict(name="call", startTimeUnixNano="1000000",endTimeUnixNano="3000000")]}]}]}
    assert next(otlp(export))["attributes"]["duration_ms"] == 2


def test_counter_and_microsecond_span_after_unrelated_metrics():
    noise = [dict(ROWS[3], record_id=str(i+10), attributes={"name":"other"}) for i in range(31)]
    metrics = [dict(ROWS[3], record_id=f"m{i}", timestamp=f"2026-01-01T00:00:0{i}Z",
                    attributes=dict(name="opspilot_http_duration_ms_sum", value=value))
               for i, value in enumerate([20, 1520])]
    trace = dict(ROWS[1], attributes=dict(operation="postgres.query", duration_us=1400000))
    rows = noise + metrics + [trace]
    assert investigate(Snapshot(rows), CONFIG, "orders", START, END)["confirmed"] == {
        "orders/slow_sql": ["1", "m1"]}
    metrics[1]["attributes"]["value"] = 1
    assert not investigate(Snapshot(rows), CONFIG, "orders", START, END)["confirmed"]


def test_final_turn_has_no_tools():
    model = reviewer(["0", "1"])
    result = investigate(Snapshot(ROWS), CONFIG, "orders", START, END, [model], max_queries=1)
    assert result["status"] == "abstain"
    assert model.complete.call_count == 2
    assert not json.loads(model.complete.call_args.args[1])["tools"]

import json
from unittest.mock import Mock

from opspilot.autonomous import investigate
from opspilot.sources import Snapshot, profile


def test_source_inventory_and_endpoint_correlation():
    config = profile("profiles/prometheus.json")
    start = "2026-12-13T00:00:00Z"
    rows = [dict(service="prometheus", source="traces", timestamp=start, record_id="a",
                 attributes=dict(operation="query", http_status=400, invalid_parameter="time")),
            dict(service="prometheus", source="metrics", timestamp=start, record_id="b",
                 attributes=dict(name="prometheus_http_requests_total", handler="query",
                                 status_code=400, value=1))]

    def run():
        model = Mock()
        model.complete.side_effect = [
            {"data":{"action":"query","tool":"metrics"}},
            {"data":{"action":"finish","causes":{"prometheus/invalid_time":["a","b"]}}}]
        report = investigate(Snapshot(rows), config, "prometheus", start, "2026-12-13T00:01:00Z",
                             [model], initial=("traces",), max_queries=1)
        context = json.loads(model.complete.call_args_list[0].args[1])
        assert context["tools"] == ["metrics"]
        assert set(context["facts"]) == {"a"}
        assert "rules" not in context
        return report

    assert run()["confirmed"] == {"prometheus/invalid_time":["a","b"]}
    rows[1]["attributes"]["handler"] = "query_range"
    assert run()["status"] == "abstain"
    rows.pop()
    assert run()["status"] == "abstain"

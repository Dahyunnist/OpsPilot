from __future__ import annotations

from datetime import datetime, timezone
import json

from unittest.mock import patch

from opspilot.mcp_servers import build_live_telemetry_server
from opspilot.telemetry import LabTelemetry


START = "2026-10-23T10:00:00Z"
END = "2026-10-23T10:10:00Z"
TRACE_ID = "synthetic-mcp-dns-trace"
ORDER_ID = "synthetic-mcp-dns-order"


def _row(source: str, record_id: str, timestamp: str, *, service: str | None = None,
         trace_id: str | None = None, attributes: dict | None = None,
         raw: dict | None = None) -> dict:
    return {"source": source, "record_id": record_id, "timestamp": timestamp,
        "service": service, "trace_id": trace_id, "attributes": attributes or {}, "raw": raw or {}}


class SyntheticWindowTelemetry:
    def __init__(self, *, omit_deployment: bool = False) -> None:
        self.omit_deployment = omit_deployment
        self.calls: list[tuple[str, str, str, int]] = []
        self.records = {
            "metrics": [],
            "logs": [
                _row("logs", "dns-log", "2026-10-23T10:06:22Z", service="orders", trace_id=TRACE_ID,
                    raw={"severity": "error", "service_version": "v2", "order_id": ORDER_ID,
                        "trace_id": TRACE_ID, "message": "inventory dependency failed",
                        "attributes": {"error_type": "URLError", "dependency_host": "inventory-v2",
                            "error_reason": "No address associated with hostname"}}),
                _row("logs", "outside-window-log", END, service="orders", trace_id=TRACE_ID,
                    raw={"severity": "error", "service_version": "v2", "order_id": ORDER_ID,
                        "attributes": {"error_type": "URLError", "dependency_host": "inventory-v2"}}),
            ],
            "traces": [
                _row("traces", "gateway-span", "2026-10-23T10:06:22Z", service="gateway",
                    trace_id=TRACE_ID, attributes={"span_id": "gateway-span", "operation": "gateway/checkout",
                        "attributes": {"opspilot.order_id": ORDER_ID, "http.response.status_code": 502}}),
                _row("traces", "orders-v2-span", "2026-10-23T10:06:22.200Z", service="orders",
                    trace_id=TRACE_ID, attributes={"span_id": "orders-span", "parent_span_id": "gateway-span",
                        "operation": "orders/orders", "attributes": {"service.version": "v2",
                            "opspilot.order_id": ORDER_ID, "http.response.status_code": 500}}),
                _row("traces", "outside-window-span", END, service="orders", trace_id=TRACE_ID,
                    attributes={"span_id": "outside-span", "operation": "orders/orders"}),
            ],
            "deployments": [
                _row("deployments", "outside-window-deployment", "2026-10-23T09:59:59Z",
                    service="orders", attributes={"version": "v2"}),
                _row("deployments", "v2-deployment", "2026-10-23T10:04:00Z",
                    service="orders", attributes={"version": "v2"}),
                _row("deployments", "end-boundary-deployment", END,
                    service="orders", attributes={"version": "v2"}),
            ],
        }

    def _query(self, source: str, start: str, end: str, limit: int) -> dict:
        lower, upper, checked_limit = LabTelemetry._bounds(start, end, limit)
        self.calls.append((source, start, end, checked_limit))
        selected = []
        for row in self.records[source]:
            timestamp = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).astimezone(timezone.utc)
            if lower <= timestamp < upper:
                selected.append(row)
        if source == "deployments" and self.omit_deployment:
            selected = []
        return {"query": {"start": start, "end": end, "limit": limit}, "records": selected}

    def metrics(self, start: str, end: str, limit: int = 100) -> dict:
        return self._query("metrics", start, end, limit)

    def logs(self, start: str, end: str, limit: int = 100) -> dict:
        return self._query("logs", start, end, limit)

    def traces(self, start: str, end: str, limit: int = 100) -> dict:
        return self._query("traces", start, end, limit)

    def deployments(self, start: str, end: str, limit: int = 100) -> dict:
        return self._query("deployments", start, end, limit)


def _tool_json(result) -> dict:
    return json.loads(result)


def _run_mcp_scenario(omit_deployment: bool) -> tuple[dict, dict[str, dict], list]:
    adapter = SyntheticWindowTelemetry(omit_deployment=omit_deployment)
    with patch("opspilot.mcp_servers.LabTelemetry", return_value=adapter):
        server = build_live_telemetry_server()
        args = {"start": START, "end": END, "limit": 20}
        call = lambda name: server._tool_manager.get_tool(name).fn(**args)
        logs = _tool_json(call("query_live_logs"))
        traces = _tool_json(call("query_live_traces"))
        deployments = _tool_json(call("query_live_deployments"))
        report = _tool_json(call("investigate_live_incident"))
    return report, {"logs": logs, "traces": traces, "deployments": deployments}, adapter.calls


def test_live_mcp_bad_release_concludes_with_v2_deployment_and_dns_evidence():
    positive, reads, calls = _run_mcp_scenario(False)
    assert [row["record_id"] for row in reads["logs"]["records"]] == ["dns-log"]
    assert [row["record_id"] for row in reads["traces"]["records"]] == ["gateway-span", "orders-v2-span"]
    assert [row["record_id"] for row in reads["deployments"]["records"]] == ["v2-deployment"]
    assert positive["window"] == {"start": START, "end": END}
    assert positive["root_causes"] == ["invalid_release_configuration"]
    release = next(row for row in positive["hypotheses"] if row["id"] == "invalid_release_configuration")
    assert release["evidence_relationship"] == "deployment_version_log_trace_correlation"
    assert {link["type"] for link in release["evidence_links"]} == {
        "deployment_precedes_same_version_error", "same_request_orders_span"}
    assert all((source, START, END, 20) in calls for source in ("logs", "traces", "deployments"))


def test_live_mcp_bad_release_abstains_when_deployment_evidence_is_missing():
    missing, missing_reads, missing_calls = _run_mcp_scenario(True)
    assert missing_reads["deployments"]["records"] == []
    assert missing["root_causes"] == []
    assert missing["status"] == "insufficient_evidence"
    assert missing["confidence"] == "abstain"
    assert all((source, START, END, 20) in missing_calls for source in ("logs", "traces", "deployments"))

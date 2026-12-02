"""Exercise six synthetic telemetry-source failures through real loopback HTTP."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
import time
from typing import Any
from urllib.parse import urlsplit

from opspilot.telemetry import LabTelemetry


FAULTS = {"logs_unavailable", "trace_export_delay", "metrics_unavailable", "deployment_gap", "logs_truncated", "orphan_trace"}


def run_source_fault(fault: str) -> dict[str, Any]:
    if fault not in FAULTS:
        raise ValueError("unsupported source fault")
    now = datetime.now(timezone.utc)
    lower = (now - timedelta(seconds=30)).isoformat().replace("+00:00", "Z")
    upper = (now + timedelta(seconds=30)).isoformat().replace("+00:00", "Z")
    state = {"fault": fault, "trace_requests": 0, "requests": 0,
        "trace_ready_at": time.monotonic() + 0.4}
    stamp = now.isoformat().replace("+00:00", "Z")
    epoch_us = int(now.timestamp() * 1_000_000)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            return

        def respond(self, status: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:
            state["requests"] += 1
            path = urlsplit(self.path).path
            if path == "/logs":
                if fault == "logs_unavailable":
                    self.respond(503, {"error": "synthetic source unavailable"})
                    return
                count = 2 if fault == "logs_truncated" else 0
                rows = [{"timestamp": stamp, "severity": "error", "message": "synthetic bounded log", "service": "orders"} for _ in range(count)]
                self.respond(200, {"records": rows})
                return
            if path == "/deployments":
                self.respond(200, {"records": []})
                return
            if path == "/api/v1/query_range":
                self.respond(200, {"status": "error" if fault == "metrics_unavailable" else "success", "data": {"result": []}})
                return
            if path == "/api/traces":
                state["trace_requests"] += 1
                if fault == "trace_export_delay" and time.monotonic() < state["trace_ready_at"]:
                    self.respond(200, {"data": []})
                    return
                if fault == "orphan_trace" or fault == "trace_export_delay":
                    self.respond(200, {"data": [{
                        "traceID": "synthetictrace0001", "processes": {"p1": {"serviceName": "orders"}},
                        "spans": [{"spanID": "syntheticspan01", "operationName": "orders.checkout", "startTime": epoch_us,
                                   "duration": 1000, "processID": "p1", "references": [], "tags": []}],
                    }]})
                    return
                self.respond(200, {"data": []})
                return
            self.respond(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    telemetry = LabTelemetry(prometheus=base, jaeger=base, gateway=base,
        services={"orders": base, "inventory": base, "payment": base}, timeout_seconds=1)
    result: dict[str, Any] = {"schema_version": 1, "artifact_type": "op1_source_fault_harness", "case_id": fault,
        "status": "blocked", "compose_status": "pending", "model_calls": 0, "source_status": None, "evidence": {}}
    try:
        if fault == "logs_unavailable":
            observed = telemetry.logs(lower, upper, limit=10)
            result["source_status"] = "error" if observed["failed_services"] else "ok"
            result["evidence"] = {"failed_service_count": len(observed["failed_services"]), "record_count": len(observed["records"])}
            passed = result["source_status"] == "error"
        elif fault == "trace_export_delay":
            first = telemetry.traces(lower, upper, limit=10)
            time.sleep(0.6)
            later = telemetry.traces(lower, upper, limit=10)
            result["source_status"] = "empty" if not first["records"] else "ok"
            result["evidence"] = {"initial_record_count": len(first["records"]), "later_record_count": len(later["records"]), "recovered": bool(later["records"])}
            passed = result["source_status"] == "empty" and bool(later["records"])
        elif fault == "metrics_unavailable":
            try:
                telemetry.metrics(lower, upper, limit=10)
                source_status = "ok"
            except (OSError, ValueError):
                source_status = "error"
            result["source_status"] = source_status
            result["evidence"] = {"query_failed": source_status == "error", "record_count": 0}
            passed = source_status == "error"
        elif fault == "deployment_gap":
            observed = telemetry.deployments(lower, upper, limit=10)
            result["source_status"] = "empty" if not observed["records"] else "ok"
            result["evidence"] = {"record_count": len(observed["records"]), "bounded_window": True}
            passed = result["source_status"] == "empty"
        elif fault == "logs_truncated":
            observed = telemetry.logs(lower, upper, limit=1)
            result["source_status"] = "truncated" if observed["truncated"] else "ok"
            result["evidence"] = {"returned_record_count": len(observed["records"]), "truncated": observed["truncated"], "limit": 1}
            passed = observed["truncated"] and len(observed["records"]) == 1
        else:
            observed = telemetry.traces(lower, upper, limit=10)
            rows = observed["records"]
            has_order = any("opspilot.order_id" in row.get("attributes", {}).get("attributes", {}) for row in rows)
            result["source_status"] = "orphaned" if rows and not has_order else "ok"
            result["evidence"] = {"record_count": len(rows), "order_correlation": has_order, "decision": "abstain" if rows and not has_order else "review"}
            passed = bool(rows) and not has_order and result["evidence"]["decision"] == "abstain"
        result["status"] = "passed" if passed else "failed"
        result["request_count"] = state["requests"]
        return result
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def run_all_source_faults() -> dict[str, Any]:
    cases = [run_source_fault(fault) for fault in sorted(FAULTS)]
    return {"schema_version": 1, "artifact_type": "op1_source_fault_harness_matrix",
        "status": "passed" if all(row["status"] == "passed" for row in cases) else "failed",
        "compose_status": "pending", "model_calls": 0, "case_count": len(cases), "cases": cases}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fault", choices=[*sorted(FAULTS), "all"])
    args = parser.parse_args()
    result = run_all_source_faults() if args.fault == "all" else run_source_fault(args.fault)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))

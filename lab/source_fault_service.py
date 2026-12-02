"""Synthetic telemetry source for six isolated OP-2 evidence-gap replays."""

from __future__ import annotations

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from threading import Lock
import time
from urllib.parse import urlsplit


FAULTS = {
    "logs_unavailable", "trace_export_delay", "metrics_unavailable",
    "deployment_gap", "logs_truncated", "orphan_trace",
}
FAULT = os.environ.get("LAB_SOURCE_FAULT", "")
if FAULT not in FAULTS:
    raise SystemExit("unsupported synthetic source fault")

STATE = {"requests": 0, "trace_ready_at": None}
LOCK = Lock()


def _respond(handler: BaseHTTPRequestHandler, status: int, payload: dict) -> None:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args) -> None:
        return

    def do_GET(self) -> None:
        with LOCK:
            STATE["requests"] += 1
        path = urlsplit(self.path).path
        if path == "/healthz":
            _respond(self, 200, {"healthy": True, "fault": FAULT})
            return
        if path == "/__diagnostics":
            _respond(self, 200, {"request_count": STATE["requests"], "fault": FAULT})
            return
        if path == "/logs":
            if FAULT == "logs_unavailable":
                _respond(self, 503, {"error": "synthetic source unavailable"})
                return
            count = 2 if FAULT == "logs_truncated" else 0
            stamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            rows = [{"timestamp": stamp, "severity": "info", "message": "synthetic evidence-gap record",
                "service": "orders"} for _ in range(count)]
            _respond(self, 200, {"records": rows})
            return
        if path == "/deployments":
            _respond(self, 200, {"records": []})
            return
        if path == "/api/v1/query_range":
            status = "error" if FAULT == "metrics_unavailable" else "success"
            _respond(self, 200, {"status": status, "data": {"result": []}})
            return
        if path == "/api/traces":
            if FAULT == "trace_export_delay":
                with LOCK:
                    if STATE["trace_ready_at"] is None:
                        STATE["trace_ready_at"] = time.monotonic() + 1.0
                    if time.monotonic() < STATE["trace_ready_at"]:
                        _respond(self, 200, {"data": []})
                        return
            if FAULT in {"trace_export_delay", "orphan_trace"}:
                now_us = int(datetime.now(timezone.utc).timestamp() * 1_000_000)
                _respond(self, 200, {"data": [{
                    "traceID": "synthetic-orphan-trace",
                    "processes": {"p1": {"serviceName": "orders"}},
                    "spans": [{"spanID": "synthetic-span", "operationName": "orders.checkout",
                        "startTime": now_us, "duration": 1000, "processID": "p1",
                        "references": [], "tags": []}],
                }]})
                return
            _respond(self, 200, {"data": []})
            return
        _respond(self, 404, {"error": "not found"})


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
    server.serve_forever()

"""Gold-blind synthetic source snapshots for offline contract checks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from typing import Any, Mapping


ALLOWED_CASE_KEYS = frozenset({"case_id", "injection", "window_seconds"})
SYNTHETIC_GENERATOR_VERSION = "opspilot-synthetic-snapshot-v2"
INSUFFICIENT_FAULTS = frozenset({
    "logs_unavailable", "trace_export_delay", "metrics_unavailable",
    "deployment_gap", "logs_truncated", "orphan_trace",
})
FAULT_PARAMETERS = {
    "db_pool_exhaustion": {"variant", "pool_hold_seconds"},
    "dependency_timeout": {"variant", "payment_delay_seconds", "payment_timeout_seconds"},
    "bad_release": {"variant", "orders_version", "inventory_host"},
    "slow_sql": {"variant", "sql_delay_seconds"},
    "retry_storm": {"variant", "retry_failures"},
    "double_root": {"variant"}, "inventory_latency": {"variant", "inventory_delay_seconds"},
    "payment_reject": {"variant", "payment_status"}, "stale_inventory": {"variant"},
    "duplicate_delivery": {"variant"}, "redis_unavailable": {"variant", "redis_failure_mode"},
    "inventory_depleted": {"variant"},
    **{fault: {"variant"} for fault in INSUFFICIENT_FAULTS},
}


def project_case_input(case: Mapping[str, Any]) -> dict[str, Any]:
    """Read only identifiers and injection/window config; never inspect gold fields."""
    try:
        projected = {key: case[key] for key in ALLOWED_CASE_KEYS}
    except KeyError as exc:
        raise ValueError("case lacks independent synthetic injection configuration") from exc
    injection = projected["injection"]
    if (not isinstance(projected["case_id"], str) or not isinstance(injection, dict)
            or not all(isinstance(injection.get(key), str) for key in ("service", "operation", "fault"))
            or not isinstance(injection.get("parameters", {}), dict)
            or not isinstance(projected["window_seconds"], int)
            or not 1 <= projected["window_seconds"] <= 300):
        raise ValueError("invalid synthetic injection configuration")
    return projected


def build_synthetic_snapshot(projected: Mapping[str, Any], *, start: str, run_id: str,
                             source_config_sha256: str) -> dict[str, Any]:
    """Build telemetry only from projected input. Output is a contract, never host evidence."""
    if set(projected) != ALLOWED_CASE_KEYS:
        raise ValueError("snapshot input must be the gold-blind case projection")
    case_id, injection = projected["case_id"], projected["injection"]
    fault, service = injection["fault"], injection["service"]
    parameters = injection.get("parameters", {})
    if fault not in FAULT_PARAMETERS or not set(parameters) <= FAULT_PARAMETERS[fault]:
        raise ValueError("fault parameters have no reviewed synthetic contract")
    start_dt = datetime.fromisoformat(start.replace("Z", "+00:00")).astimezone(timezone.utc)
    end_dt = start_dt + timedelta(seconds=projected["window_seconds"])
    stamp = start_dt.isoformat().replace("+00:00", "Z")
    end = end_dt.isoformat().replace("+00:00", "Z")
    order = f"synthetic-{run_id}"
    trace = f"trace-{run_id}"
    seed = int(hashlib.sha256(f"{case_id}:{run_id}".encode()).hexdigest()[:8], 16)
    records: dict[str, list[dict[str, Any]]] = {name: [] for name in ("metrics", "logs", "traces", "deployments")}

    def log(source_service: str, message: str, attrs: dict[str, Any] | None = None) -> None:
        records["logs"].append({"source": "logs", "record_id": f"{case_id}-log-1", "timestamp": stamp,
            "service": source_service, "trace_id": trace, "raw": {"severity": "error", "message": message,
            "service_version": "v1", "attributes": {"opspilot.order_id": order, **(attrs or {})}}})

    def span(source_service: str, operation: str, duration: int, suffix: int = 1) -> None:
        records["traces"].append({"source": "traces", "record_id": f"{case_id}-span-{suffix}", "timestamp": stamp,
            "service": source_service, "trace_id": trace, "attributes": {"operation": operation,
            "duration_us": duration, "span_id": f"span-{run_id}-{suffix}", "parent_span_id": f"parent-{run_id}",
            "opspilot.order_id": order}})

    if fault in INSUFFICIENT_FAULTS:
        if fault == "logs_truncated":
            log(service, "synthetic bounded log record")
        elif fault == "orphan_trace":
            span(service, "checkout", 1_000)
            records["traces"][0]["attributes"].pop("opspilot.order_id")
            records["traces"][0]["attributes"].pop("parent_span_id")
        snapshot = {name: {"query": {"start": stamp, "end": end, "limit": 1 if fault == "logs_truncated" else 100},
            "records": rows} for name, rows in records.items()}
        failed_source = {"logs_unavailable": "logs", "metrics_unavailable": "metrics"}.get(fault)
        if failed_source:
            snapshot[failed_source]["failed_services"] = {service: "synthetic_source_failure"}
        if fault == "logs_truncated":
            snapshot["logs"]["truncated"] = True
    else:
        if fault == "bad_release":
            version = parameters.get("orders_version", "v2")
            dependency_host = parameters.get("inventory_host", "inventory-v2")
            records["deployments"].append({"source": "deployments", "record_id": f"{case_id}-deployment-1",
                "timestamp": stamp, "service": "orders", "attributes": {"version": version}})
            records["logs"].append({"source": "logs", "record_id": f"{case_id}-log-1", "timestamp": stamp,
                "service": "orders", "trace_id": trace, "raw": {"severity": "error", "message": "inventory lookup failed",
                "service_version": version, "attributes": {"opspilot.order_id": order,
                    "dependency_host": dependency_host, "error_type": "URLError"}}})
        elif fault in {"slow_sql", "double_root"}:
            sql_delay = float(parameters.get("sql_delay_seconds", 1.6))
            span("orders", "postgres.query", int(sql_delay * 1_000_000))
            if fault == "double_root":
                span("payment", "payment/charge", 800_000)
                log("orders", "payment attempt failed", {"error_type": "TimeoutError"})
        elif fault in {"dependency_timeout", "retry_storm"}:
            delay = float(parameters.get("payment_delay_seconds", 0.8))
            span("payment", "payment/charge", int(delay * 1_000_000))
            log("orders", "payment attempt failed", {"error_type": "TimeoutError"})
            if fault == "retry_storm":
                attempts = int(parameters.get("retry_failures", 3))
                for index in range(2, attempts + 1):
                    records["logs"].append({**records["logs"][0], "record_id": f"{case_id}-log-{index}", "timestamp": stamp})
                    span("payment", "payment/charge", int(delay * 1_000_000), suffix=index)
        elif fault == "db_pool_exhaustion":
            log("orders", "database sessions remain occupied", {"error_type": "OperationalError",
                "hold_seconds": parameters.get("pool_hold_seconds", 0)})
        elif fault == "redis_unavailable":
            log("orders", "cache connection failed", {"error_type": "ConnectionError",
                "dependency_host": parameters.get("redis_failure_mode", "redis")})
        elif fault == "duplicate_delivery":
            log("orders", "duplicate delivery replayed payment")
            span("payment", "payment/charge", 20_000)
            records["traces"].append({**records["traces"][0], "record_id": f"{case_id}-span-2", "attributes": {**records["traces"][0]["attributes"], "span_id": f"span2-{run_id}"}})
        elif fault == "inventory_depleted":
            log("inventory", "inventory exhausted", {"remaining": 0})
        elif fault == "inventory_latency":
            delay = float(parameters.get("inventory_delay_seconds", 0.9))
            span("inventory", "inventory/reserve", int(delay * 1_000_000))
        elif fault == "payment_reject":
            log("payment", "request returned an error response", {"status": injection.get("parameters", {}).get("payment_status", 503)})
        elif fault == "stale_inventory":
            log("inventory", "inventory stale replica response")
        else:
            raise ValueError("fault has no synthetic source contract")
        snapshot = {name: {"query": {"start": stamp, "end": end, "limit": 100},
            "records": rows} for name, rows in records.items()}
    return {"artifact_type": "scenario_generated_synthetic_contract", "generator_version": SYNTHETIC_GENERATOR_VERSION,
        "source_config_sha256": source_config_sha256, "case_id": case_id,
        "run_id": run_id, "seed": seed, "window": {"start": stamp, "end": end}, "model_calls": 0,
        "applied_injection_parameters": parameters,
        "host_compose_run": False, "truth_sha256": None, "gold": None, **snapshot}

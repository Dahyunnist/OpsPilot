"""Validate and summarize an OP-1 synthetic case catalog without running Docker."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


TARGET_COUNTS = {"determinable": 20, "insufficient": 6}
REQUIRED = {
    "case_id", "class", "mechanism", "mechanism_family", "injection",
    "variant_rationale", "repeat_risk", "expected_evidence", "window_seconds",
    "regression_id", "compose_status", "service_version",
}


def generate_catalog() -> dict[str, Any]:
    """Create a reviewable plan. Pending entries are never Docker acceptance evidence."""
    base = [
        ("db_pool_exhaustion", "orders", "postgres.connect", "database_pool_exhaustion", ["orders_db_errors", "db_session_pressure"]),
        ("dependency_timeout", "orders", "payment.charge", "payment_dependency_timeout", ["payment_latency", "orders_timeout"]),
        ("bad_release", "orders", "inventory.resolve", "invalid_release_configuration", ["orders_v2", "inventory_connection_errors"]),
        ("slow_sql", "orders", "postgres.query", "slow_database_query", ["postgres_slow_query", "orders_latency"]),
        ("retry_storm", "orders", "payment.retry", "retry_amplification", ["payment_attempts", "orders_retry_logs"]),
        ("double_root", "orders", "checkout.dependencies", "slow_database_query+payment_dependency_timeout", ["postgres_slow_query", "payment_latency", "orders_timeout"]),
        ("inventory_latency", "inventory", "inventory.reserve", "inventory_dependency_latency", ["inventory_duration", "orders_latency"]),
        ("payment_reject", "payment", "payment.charge", "payment_service_rejection", ["payment_503", "orders_payment_attempt_failure"]),
        ("stale_inventory", "inventory", "inventory.read", "stale_inventory_replica", ["inventory_stale_replica_response", "inventory_remaining_20"]),
        ("duplicate_delivery", "payment", "payment.deliver", "duplicate_delivery", ["duplicate_delivery_replayed_payment", "same_order_id"]),
        ("redis_unavailable", "orders", "redis.connect", "cache_dependency_unavailable", ["cache_connection_failed", "orders_cache_error"]),
        ("inventory_depleted", "inventory", "inventory.reserve", "inventory_capacity_exhausted", ["inventory_remaining_zero", "reservation_rejected"]),
    ]
    cases: list[dict[str, Any]] = []
    for index, (fault, service, operation, cause, evidence) in enumerate(base):
        item = {
            "case_id": f"op1-base-{index + 1:02d}", "class": "determinable",
            "mechanism": cause, "mechanism_family": fault,
            "injection": {"service": service, "operation": operation, "fault": fault, "parameters": {"variant": "baseline"}},
            "variant_rationale": "Existing independent fault branch; mapped from current synthetic truth catalog.",
            "repeat_risk": "low; distinct base injection branch",
            "expected_evidence": evidence, "window_seconds": 30,
            "regression_id": f"existing_op1_{fault}", "compose_status": "pending",
            "service_version": "v1", "root_causes": cause.split("+"),
        }
        item["executor"] = {"injector": fault, "adapter": "run-op1-case.ps1" if fault == "bad_release" else "run-scenario.ps1"}
        cases.append(item)
    variants = [
        ("db_pool_exhaustion", "orders", "postgres.connect", "database_pool_exhaustion", "pool threshold awaits safe runtime contract", {}, ["orders_db_errors", "db_session_pressure"], None),
        ("dependency_timeout", "orders", "payment.charge", "payment_dependency_timeout", "payment delay and timeout boundary", {"payment_delay_seconds": 2.4, "payment_timeout_seconds": 0.6}, ["payment_latency", "orders_timeout"], "run-op1-case.ps1"),
        ("slow_sql", "orders", "postgres.query", "slow_database_query", "query delay boundary", {"sql_delay_seconds": 2.0}, ["postgres_slow_query", "orders_latency"], "run-op1-case.ps1"),
        ("inventory_latency", "inventory", "inventory.reserve", "inventory_dependency_latency", "inventory delay boundary", {"inventory_delay_seconds": 1.2}, ["inventory_duration", "orders_latency"], "run-op1-case.ps1"),
        ("retry_storm", "orders", "payment.retry", "retry_amplification", "retry count boundary", {"retry_failures": 4}, ["payment_attempts", "orders_retry_logs"], "run-op1-case.ps1"),
        ("bad_release", "orders", "inventory.resolve", "invalid_release_configuration", "deployment version variant awaits runtime contract", {"planned_parameter": "inventory_host"}, ["orders_v2", "inventory_connection_errors"], None),
        ("redis_unavailable", "orders", "redis.connect", "cache_dependency_unavailable", "connection refusal variant awaits runtime contract", {"planned_parameter": "redis_fault_mode"}, ["cache_connection_failed", "orders_cache_error"], None),
        ("payment_reject", "payment", "payment.charge", "payment_service_rejection", "rejection status variant awaits runtime contract", {"planned_parameter": "payment_status"}, ["payment_503", "orders_payment_attempt_failure"], None),
    ]
    for index, (fault, service, operation, cause, rationale, parameters, evidence, adapter) in enumerate(variants):
        item = {
            "case_id": f"op1-variant-{index + 1:02d}", "class": "determinable",
            "mechanism": f"{cause}:{rationale}", "mechanism_family": fault,
            "injection": {"service": service, "operation": operation, "fault": fault, "parameters": parameters},
            "variant_rationale": rationale,
            "repeat_risk": "high; parameter variant of an existing mechanism; not an independent mechanism claim",
            "expected_evidence": evidence, "window_seconds": 30,
            "regression_id": f"pending_op1_variant_{index + 1:02d}", "compose_status": "pending",
            "service_version": "v1", "root_causes": [cause],
        }
        if adapter:
            item["executor"] = {"injector": fault, "adapter": adapter}
        else:
            blockers = {
                "db_pool_exhaustion": (
                    "Current pool-pressure injector has no distinct threshold parameter for this variant.",
                    "Add a bounded session/concurrency parameter and an oracle that proves it differs from op1-base-01.",
                ),
                "bad_release": (
                    "This variant has no allowlisted inventory-host parameter and would duplicate verified op1-base-03.",
                    "Define a distinct host/version pair with order-correlated DNS logs and deployment evidence.",
                ),
                "redis_unavailable": (
                    "The current fault raises a fixed synthetic connection error; the planned parameter has no runtime contract.",
                    "Add an isolated Redis endpoint/failure-mode parameter and verify connection-refusal logs plus recovery.",
                ),
                "payment_reject": (
                    "Payment rejection status is hard-coded; the planned status parameter is not consumed by the service.",
                    "Add an allowlisted rejection status and match payment logs, propagated checkout result, and recovery.",
                ),
            }
            item["execution_blocker"], item["required_fixture"] = blockers[fault]
        cases.append(item)
    insufficient = [
        ("logs", "orders.logs.query", "logs_unavailable", "orders logs endpoint returns no records", ["logs.status=error", "logs.records=0"]),
        ("traces", "jaeger.trace.query", "trace_export_delay", "trace source absent within bounded window", ["traces.status=empty", "trace.window=bounded"]),
        ("metrics", "prometheus.query", "metrics_unavailable", "metric source returns error", ["metrics.status=error", "metrics.records=0"]),
        ("deployments", "gateway.deployments.query", "deployment_gap", "deployment evidence missing in window", ["deployments.status=empty", "deployment.window=bounded"]),
        ("logs", "orders.logs.query", "logs_truncated", "bounded log result is truncated before decisive records", ["logs.truncated=true", "logs.limit=1"]),
        ("traces", "jaeger.trace.query", "orphan_trace", "trace lacks matching checkout span", ["trace.parent_id=missing", "trace.order_id=missing"]),
    ]
    insufficient_fixtures = {
        "logs_unavailable": "Inject a bounded logs-source error and assert source status survives snapshot serialization.",
        "trace_export_delay": "Delay only local trace export; prove the bounded query is empty before later export and recovery.",
        "metrics_unavailable": "Inject a local Prometheus query failure and preserve error status with zero records.",
        "deployment_gap": "Omit only the case-scoped deployment record; reject stale/out-of-window records and verify recovery.",
        "logs_truncated": "Exceed the bounded log limit with a decisive record beyond it; report truncation, not absence.",
        "orphan_trace": "Emit a trace without matching parent/order correlation and assert the evaluator abstains.",
    }
    for index, (service, operation, fault, reason, evidence) in enumerate(insufficient):
        cases.append({
            "case_id": f"op1-insufficient-{index + 1:02d}", "class": "insufficient",
            "mechanism": f"evidence_gap:{fault}", "mechanism_family": "evidence_integrity",
            "injection": {"service": service, "operation": operation, "fault": fault, "parameters": {"variant": "source_fault"}},
            "variant_rationale": reason,
            "repeat_risk": "medium; evidence fault differs by source or contradiction mode",
            "expected_evidence": evidence, "window_seconds": 30,
            "regression_id": f"pending_op1_insufficient_{index + 1:02d}", "compose_status": "pending",
            "service_version": "v1", "insufficiency_reason": reason,
            "execution_blocker": "Current coverage is a Python contract fixture; no Compose-backed source-failure adapter exists.",
            "required_fixture": insufficient_fixtures[fault],
            "offline_fixture_ref": "tests/test_op2_route_only_and_contract_coverage.py",
        })
    return {"schema_version": 1, "cases": cases}


def validate_catalog(catalog: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    cases = catalog.get("cases")
    if not isinstance(cases, list):
        return ["cases must be a list"]
    if len(cases) != sum(TARGET_COUNTS.values()):
        errors.append("catalog must contain exactly 26 cases")
    counts = {kind: 0 for kind in TARGET_COUNTS}
    seen_ids: set[str] = set()
    seen_mechanisms: set[str] = set()
    seen_injections: set[str] = set()
    for index, case in enumerate(cases):
        prefix = f"cases[{index}]"
        if not isinstance(case, dict):
            errors.append(f"{prefix} must be an object")
            continue
        missing = REQUIRED - case.keys()
        if missing:
            errors.append(f"{prefix} missing fields: {','.join(sorted(missing))}")
            continue
        case_id, kind = case["case_id"], case["class"]
        if not isinstance(case_id, str) or not case_id.strip() or case_id in seen_ids:
            errors.append(f"{prefix} has empty or duplicate case_id")
        seen_ids.add(case_id)
        if kind not in counts:
            errors.append(f"{prefix} has invalid class")
        else:
            counts[kind] += 1
        mechanism = case["mechanism"]
        if not isinstance(mechanism, str) or not mechanism.strip():
            errors.append(f"{prefix} has empty mechanism")
        elif mechanism in seen_mechanisms:
            errors.append(f"{prefix} has duplicate mechanism")
        else:
            seen_mechanisms.add(mechanism)
        for text_field in ("mechanism_family", "variant_rationale", "repeat_risk", "service_version"):
            if not isinstance(case[text_field], str) or not case[text_field].strip():
                errors.append(f"{prefix} {text_field} is required")
        injection = case["injection"]
        if not isinstance(injection, dict) or not all(
            isinstance(injection.get(key), str) and injection[key].strip()
            for key in ("service", "operation", "fault")
        ):
            errors.append(f"{prefix} injection requires service, operation, and fault")
        else:
            parameters = injection.get("parameters")
            if not isinstance(parameters, dict):
                errors.append(f"{prefix} injection parameters must be an object")
                parameters = {}
            key = json.dumps([injection["service"], injection["operation"], injection["fault"], parameters], sort_keys=True)
            if key in seen_injections:
                errors.append(f"{prefix} duplicates an injection")
            else:
                seen_injections.add(key)
        evidence = case["expected_evidence"]
        if not isinstance(evidence, list) or not evidence or any(not isinstance(item, str) or not item.strip() for item in evidence):
            errors.append(f"{prefix} expected_evidence must be a non-empty string list")
        if not isinstance(case["window_seconds"], int) or not 1 <= case["window_seconds"] <= 300:
            errors.append(f"{prefix} window_seconds must be between 1 and 300")
        if not isinstance(case["regression_id"], str) or not case["regression_id"].strip():
            errors.append(f"{prefix} regression_id is required")
        if case["compose_status"] not in {"verified", "pending"}:
            errors.append(f"{prefix} compose_status must be verified or pending")
        if case["compose_status"] == "pending" and not case.get("executor"):
            for field in ("execution_blocker", "required_fixture"):
                if not isinstance(case.get(field), str) or not case[field].strip():
                    errors.append(f"{prefix} pending case without executor requires {field}")
        if kind == "insufficient" and not case.get("insufficiency_reason"):
            errors.append(f"{prefix} insufficient case requires insufficiency_reason")
        if kind == "insufficient" and not isinstance(case.get("offline_fixture_ref"), str):
            errors.append(f"{prefix} insufficient case requires offline_fixture_ref")
        if kind == "determinable" and not case.get("root_causes"):
            errors.append(f"{prefix} determinable case requires root_causes")
    if counts != TARGET_COUNTS:
        errors.append("catalog class counts must be 20 determinable and 6 insufficient")
    return errors


def build_summary(catalog: dict[str, Any]) -> dict[str, Any]:
    errors = validate_catalog(catalog)
    cases = catalog.get("cases", [])
    return {
        "schema_version": 1,
        "artifact_type": "op1_case_catalog_audit",
        "status": "passed" if not errors else "blocked",
        "case_count": len(cases) if isinstance(cases, list) else 0,
        "class_counts": {
            kind: sum(1 for case in cases if isinstance(case, dict) and case.get("class") == kind)
            for kind in TARGET_COUNTS
        } if isinstance(cases, list) else {kind: 0 for kind in TARGET_COUNTS},
        "compose_replays_required": sum(
            1 for case in cases if isinstance(case, dict) and case.get("compose_status") != "verified"
        ) if isinstance(cases, list) else 0,
        "unique_mechanism_count": len({case.get("mechanism") for case in cases if isinstance(case, dict)}),
        "unique_injection_count": len({json.dumps(case.get("injection"), sort_keys=True) for case in cases if isinstance(case, dict)}),
        "explicit_injector_mapping_count": sum(1 for case in cases if isinstance(case, dict) and isinstance(case.get("executor"), dict)),
        "high_repeat_risk_count": sum(1 for case in cases if isinstance(case, dict) and str(case.get("repeat_risk", "")).startswith("high")) if isinstance(cases, list) else 0,
        "service_version_coverage": sorted({case.get("service_version") for case in cases if isinstance(case, dict) and case.get("service_version")}),
        "errors": errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path, nargs="?")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--generate", action="store_true", help="write the reviewed 26-case planning catalog")
    args = parser.parse_args()
    if args.generate:
        catalog = generate_catalog()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return 0
    elif args.catalog:
        catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    else:
        parser.error("catalog path is required unless --generate is used")
    summary = build_summary(catalog)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if summary["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())

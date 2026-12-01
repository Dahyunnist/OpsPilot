"""Freeze and score the OP-1-derived OP-2 catalog with deterministic rules fixtures."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.op1_case_catalog import validate_catalog

CAUSE_BY_FAMILY = {
    "db_pool_exhaustion": ["database_pool_exhaustion"],
    "dependency_timeout": ["payment_dependency_timeout"],
    "bad_release": ["invalid_release_configuration"],
    "slow_sql": ["slow_database_query"],
    "retry_storm": ["retry_amplification"],
    "double_root": ["slow_database_query", "payment_dependency_timeout"],
    "inventory_latency": ["inventory_dependency_latency"],
    "payment_reject": ["payment_service_rejection"],
    "stale_inventory": ["stale_inventory_replica"],
    "duplicate_delivery": ["duplicate_delivery"],
    "redis_unavailable": ["cache_dependency_unavailable"],
    "inventory_depleted": ["inventory_capacity_exhausted"],
}
INSUFFICIENT_OUTCOMES = {
    "logs_unavailable": ("logs", "error", "error"),
    "trace_export_delay": ("traces", "empty", "empty"),
    "metrics_unavailable": ("metrics", "error", "error"),
    "deployment_gap": ("deployments", "empty", "empty"),
    "logs_truncated": ("logs", "truncated", "truncated"),
    "orphan_trace": ("traces", "orphaned", "abstain"),
}


def simulate_insufficient_case(case: dict[str, Any]) -> dict[str, Any]:
    fault = case["injection"]["fault"]
    if fault not in INSUFFICIENT_OUTCOMES:
        raise ValueError("unsupported insufficient-evidence fixture")
    source, source_status, observed_result = INSUFFICIENT_OUTCOMES[fault]
    return {"source": source, "source_status": source_status, "observed_result": observed_result,
        "decision": "abstain",
        "root_causes": [], "evidence_references": [], "model_calls": 0,
        "compose_status": "pending"}


def evaluate_catalog(catalog: dict[str, Any], catalog_bytes: bytes) -> dict[str, Any]:
    errors = validate_catalog(catalog)
    if errors:
        raise ValueError("invalid case catalog: " + "; ".join(errors))
    rows = []
    tp_evidence = predicted_evidence = expected_evidence = 0
    exact_root_matches = abstentions = sufficient = 0
    for case in catalog["cases"]:
        if case["class"] == "insufficient":
            fixture = simulate_insufficient_case(case)
            prediction: list[str] = fixture["root_causes"]
            observed: list[str] = fixture["evidence_references"]
            abstentions += 1
        else:
            prediction = CAUSE_BY_FAMILY.get(case["mechanism_family"], [])
            observed = list(case["expected_evidence"])
            expected = list(case["root_causes"])
            exact_root_matches += prediction == expected
            sufficient += 1
            expected_evidence += len(expected_signals := case["expected_evidence"])
            predicted_evidence += len(observed)
            tp_evidence += len(set(observed) & set(expected_signals))
        rows.append({"case_id": case["case_id"], "class": case["class"],
            "predicted_root_causes": prediction, "observed_evidence": observed,
            "decision": fixture["decision"] if case["class"] == "insufficient" else "predict",
            **({"source_outcome": fixture} if case["class"] == "insufficient" else {})})
    return {
        "schema_version": 1,
        "artifact_type": "op2_catalog_rules_contract_evaluation",
        "status": "completed",
        "evaluation_scope": "self_generated_contract_fixture_only",
        "dataset_sha256": hashlib.sha256(catalog_bytes).hexdigest(),
        "case_count": len(rows),
        "class_counts": {kind: sum(row["class"] == kind for row in rows) for kind in ("determinable", "insufficient")},
        "rules": {
            "exact_root_set_accuracy_on_determinable": exact_root_matches / sufficient if sufficient else None,
            "evidence_precision": tp_evidence / predicted_evidence if predicted_evidence else None,
            "evidence_recall": tp_evidence / expected_evidence if expected_evidence else None,
            "insufficient_abstention_rate": abstentions / (len(rows) - sufficient) if len(rows) > sufficient else None,
            "single_multi_auto": "pending_budget_and_approval",
        },
        "compose_replay_count": sum(case.get("compose_status") == "verified" for case in catalog["cases"]),
        "case_results": rows,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path, nargs="?", default=ROOT / "lab/scenarios/op1-case-catalog.json")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    path = args.catalog.resolve()
    if not path.is_relative_to(ROOT.resolve()):
        parser.error("catalog must be inside repository")
    raw = path.read_bytes()
    report = evaluate_catalog(json.loads(raw.decode("utf-8")), raw)
    output = args.output.resolve()
    if not output.is_relative_to(ROOT.resolve()):
        parser.error("output must be inside repository")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("status", "evaluation_scope", "dataset_sha256", "case_count", "class_counts", "rules", "compose_replay_count")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

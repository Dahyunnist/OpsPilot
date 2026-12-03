"""Score synthetic Compose snapshots with the deterministic rules strategy only."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
from typing import Any
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from opspilot.run_manifest import validate_op_run_artifact
from opspilot.strategy_eval import evaluate_snapshot, score_case
from scripts.evaluate_lab import _gold_evidence


def evaluate_run_result(result_path: Path, catalog: dict[str, Any]) -> dict[str, Any]:
    result_path = result_path.resolve()
    if not result_path.is_relative_to(ROOT.resolve()):
        raise ValueError("run result must stay inside repository")
    run_result = json.loads(result_path.read_text(encoding="utf-8"))
    case_id = run_result.get("case_id")
    matches = [item for item in catalog.get("cases", []) if item.get("case_id") == case_id]
    if len(matches) != 1 or matches[0].get("class") != "determinable":
        raise ValueError("run result does not identify one determinable synthetic case")
    if run_result.get("status") != "passed" or run_result.get("synthetic_only") is not True:
        raise ValueError("only passed synthetic host runs can enter rules evaluation")
    case = matches[0]
    snapshot = result_path.with_name(result_path.stem + ".snapshot.json")
    manifest_path = snapshot.with_suffix(".run-manifest.json")
    raw = snapshot.read_bytes()
    snapshot_sha = hashlib.sha256(raw).hexdigest()
    if snapshot_sha != run_result.get("snapshot_sha256"):
        raise ValueError("snapshot hash differs from case run result")
    snapshot_data = json.loads(raw.decode("utf-8"))
    if snapshot_data.get("capture_status"):
        raise ValueError("telemetry snapshot is incomplete")
    manifest_artifact = json.loads(manifest_path.read_text(encoding="utf-8"))
    errors = validate_op_run_artifact(manifest_artifact, is_new_run=True)
    if errors:
        raise ValueError("snapshot manifest validation failed")
    manifest = manifest_artifact["op_run_manifest"]
    parameters = manifest.get("parameters", {})
    if (manifest.get("run_id") != run_result.get("run_id") or
        manifest.get("dataset_id") != case_id or manifest.get("truth_sha256") is not None or
        manifest.get("model_id") != "none" or manifest.get("cost_usd_estimate") != 0 or
        parameters.get("model_calls") != 0 or parameters.get("synthetic_only") is not True or
        parameters.get("gold_separation") != "expected_labels_not_in_snapshot" or
        parameters.get("seed") != run_result.get("seed")):
        raise ValueError("snapshot manifest does not bind run, seed, zero-call, and gold separation")
    starts = parameters.get("query_starts", [])
    ends = parameters.get("query_ends", [])
    if len(starts) != 1 or len(ends) != 1:
        raise ValueError("snapshot must contain one bounded evidence window")

    # The rules investigator sees telemetry only. Gold enters after prediction, for scoring.
    evaluation = evaluate_snapshot(case_id, starts[0], ends[0], snapshot_data,
        strategies=("rules",), retry_truncated=False)
    gold_refs = _gold_evidence(case["root_causes"], snapshot_data)
    scored = score_case(evaluation, case["root_causes"], gold_refs)
    rules = scored["strategies"]["rules"]
    result_rel = result_path.relative_to(ROOT.resolve()).as_posix()
    return {
        "case_id": case_id, "run_id": run_result["run_id"], "run_result": result_rel,
        "snapshot_sha256": snapshot_sha, "snapshot_manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "status": "completed", "source_status": evaluation["source_status"],
        "source_counts": evaluation["source_counts"],
        "prediction": rules["prediction"], "metrics": rules["metrics"],
        "latency_ms": rules["duration_ms"], "model_calls": rules["model_calls"],
        "cost_usd_estimate": rules["provider_rate_estimate_usd"],
    }


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    completed = [row for row in rows if row.get("status") == "completed"]
    metrics = [row["metrics"] for row in completed]
    latencies = sorted(row["latency_ms"] for row in completed if isinstance(row.get("latency_ms"), (int, float)))
    tp = sum(item["evidence_true_positive"] for item in metrics)
    predicted = sum(item["evidence_predicted"] for item in metrics)
    gold = sum(item["evidence_gold"] for item in metrics)
    exact = sum(bool(item["exact_root_set"]) for item in metrics)
    abstained = sum(row.get("prediction", {}).get("status") == "insufficient_evidence" for row in completed)
    p95 = latencies[max(0, math.ceil(0.95 * len(latencies)) - 1)] if latencies else None
    return {
        "case_count": len(rows), "completed_count": len(completed),
        "exact_root_set_rate": exact / len(metrics) if metrics else None,
        "evidence_precision": tp / predicted if predicted else 0.0,
        "evidence_recall": tp / gold if gold else None,
        "abstention_rate": abstained / len(completed) if completed else None,
        "rules_latency_p95_ms": p95,
        "model_calls": sum(row.get("model_calls", 0) for row in completed),
        "cost_usd_estimate": sum(row.get("cost_usd_estimate", 0) for row in completed),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=ROOT / "lab/scenarios/op1-case-catalog.json")
    parser.add_argument("--run-result", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--matrix-run-id", default=None)
    args = parser.parse_args(argv)
    catalog_path = args.catalog.resolve()
    output = args.output.resolve()
    if not catalog_path.is_relative_to(ROOT.resolve()) or not output.is_relative_to(ROOT.resolve()):
        parser.error("catalog and output must stay inside repository")
    catalog_bytes = catalog_path.read_bytes()
    catalog = json.loads(catalog_bytes.decode("utf-8"))
    rows = []
    for run_result in args.run_result:
        try:
            rows.append(evaluate_run_result(run_result, catalog))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            rows.append({"case_id": run_result.stem, "status": "failed", "failure_reason": type(exc).__name__})
    report = {
        "schema_version": 1, "artifact_type": "op2_synthetic_compose_rules_matrix",
        "status": "completed" if rows and all(row.get("status") == "completed" for row in rows) else "partial",
        "evaluation_scope": "synthetic_isolated_compose_rules_only",
        "gold_separation": "truth_loaded_after_rules_prediction_for_scoring",
        "matrix_run_id": args.matrix_run_id or str(uuid.uuid4()),
        "source_catalog_sha256": hashlib.sha256(catalog_bytes).hexdigest(),
        "model_calls": 0, "cases": rows, "summary": summarize(rows),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".tmp")
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(output)
    print(json.dumps({"status": report["status"], "summary": report["summary"]}, ensure_ascii=False))
    return 0 if report["status"] == "completed" else 2


if __name__ == "__main__":
    raise SystemExit(main())

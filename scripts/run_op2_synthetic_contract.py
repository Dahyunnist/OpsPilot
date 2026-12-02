"""Generate, investigate, then independently score gold-blind synthetic contracts."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from opspilot.synthetic_snapshot import build_synthetic_snapshot, project_case_input
from opspilot.strategy_eval import evaluate_snapshot, score_case
from scripts.evaluate_lab import _gold_evidence

CATALOG = ROOT / "lab/scenarios/op1-case-catalog.json"


def _inside(path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(ROOT.resolve()):
        raise ValueError("artifact directory must stay inside repository")
    return resolved


def generate(catalog_path: Path, output: Path) -> dict:
    catalog_bytes = catalog_path.read_bytes()
    catalog = json.loads(catalog_bytes)
    cases = catalog.get("cases", [])
    if len(cases) != 26:
        raise ValueError("expected 26 configured synthetic cases")
    run_id = str(uuid.uuid4())
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    base_time = datetime(2026, 12, 2, tzinfo=timezone.utc)
    for index, case in enumerate(cases):
        projected = project_case_input(case)
        case_run_id = f"{run_id}:{projected['case_id']}"
        start = (base_time + timedelta(minutes=index)).isoformat().replace("+00:00", "Z")
        snapshot = build_synthetic_snapshot(projected, start=start, run_id=case_run_id)
        name = f"{projected['case_id']}.snapshot.json"
        data = (json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
        (output / name).write_bytes(data)
        rows.append({"case_id": projected["case_id"], "run_id": case_run_id,
            "seed": snapshot["seed"], "window": snapshot["window"],
            "snapshot": name, "snapshot_sha256": hashlib.sha256(data).hexdigest()})
    index = {"artifact_type": "scenario_generated_synthetic_contract", "status": "frozen",
        "matrix_run_id": run_id, "source_catalog_sha256": hashlib.sha256(catalog_bytes).hexdigest(),
        "case_count": len(rows), "host_compose_run": False, "model_calls": 0,
        "gold_separation": "snapshot_generation_reads_case_id_injection_window_only",
        "cases": rows}
    (output / "snapshot-index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return index


def investigate(snapshot_dir: Path, output: Path) -> dict:
    index = json.loads((snapshot_dir / "snapshot-index.json").read_text(encoding="utf-8"))
    if index.get("artifact_type") != "scenario_generated_synthetic_contract" or index.get("case_count") != 26:
        raise ValueError("invalid synthetic contract index")
    rows = []
    for item in index["cases"]:
        path = (snapshot_dir / item["snapshot"]).resolve()
        if not path.is_relative_to(snapshot_dir.resolve()):
            raise ValueError("snapshot path escapes frozen bundle")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != item["snapshot_sha256"]:
            raise ValueError("snapshot hash mismatch")
        snapshot = json.loads(raw)
        if snapshot.get("artifact_type") != "scenario_generated_synthetic_contract" or snapshot.get("gold") is not None:
            raise ValueError("snapshot is not a gold-blind synthetic contract")
        start, end = snapshot["window"]["start"], snapshot["window"]["end"]
        source_results = {name: snapshot[name] for name in ("metrics", "logs", "traces", "deployments")}
        evaluation = evaluate_snapshot(item["case_id"], start, end, source_results,
            strategies=("rules",), retry_truncated=False)
        rows.append({"case_id": item["case_id"], "run_id": item["run_id"],
            "snapshot": item["snapshot"], "snapshot_sha256": item["snapshot_sha256"], "evaluation": evaluation})
    result = {"artifact_type": "scenario_generated_synthetic_contract_agent_output",
        "status": "completed", "matrix_run_id": index["matrix_run_id"], "model_calls": 0,
        "cases": rows}
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def score(agent_output_path: Path, snapshot_dir: Path, catalog_path: Path, output: Path) -> dict:
    agent = json.loads(agent_output_path.read_text(encoding="utf-8"))
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    if (agent.get("artifact_type") != "scenario_generated_synthetic_contract_agent_output"
            or agent.get("status") != "completed" or agent.get("model_calls") != 0):
        raise ValueError("independent scorer requires completed zero-call raw agent output")
    by_id = {case["case_id"]: case for case in catalog["cases"]}
    scored = []
    seen: set[str] = set()
    for row in agent.get("cases", []):
        case = by_id.get(row.get("case_id"))
        if not case or case["case_id"] in seen:
            raise ValueError("agent output contains unknown or duplicate case")
        seen.add(case["case_id"])
        evaluation = row["evaluation"]
        snapshot_path = (snapshot_dir / row["snapshot"]).resolve()
        if not snapshot_path.is_relative_to(snapshot_dir.resolve()) or not snapshot_path.is_file():
            raise ValueError("frozen snapshot required by independent scorer is missing")
        snapshot_raw = snapshot_path.read_bytes()
        if hashlib.sha256(snapshot_raw).hexdigest() != row.get("snapshot_sha256"):
            raise ValueError("scorer snapshot hash differs from agent result")
        snapshot = json.loads(snapshot_raw)
        source_results = {name: snapshot[name] for name in ("metrics", "logs", "traces", "deployments")}
        if case["class"] == "insufficient":
            prediction = evaluation["strategies"]["rules"]["prediction"]
            scored.append({"case_id": case["case_id"], "status": "completed",
                "abstained": prediction.get("status") == "insufficient_evidence",
                "prediction": prediction})
            continue
        gold = _gold_evidence(case["root_causes"], source_results)
        result = score_case(evaluation, case["root_causes"], gold)
        prediction = evaluation["strategies"]["rules"]["prediction"].get("root_causes", [])
        predicted_roots, gold_roots = set(prediction), set(case["root_causes"])
        root_tp = len(predicted_roots & gold_roots)
        scored.append({"case_id": case["case_id"], "status": "completed",
            "metrics": {**result["strategies"]["rules"]["metrics"],
                "root_true_positive": root_tp, "root_predicted": len(predicted_roots),
                "root_gold": len(gold_roots),
                "root_precision": root_tp / len(predicted_roots) if predicted_roots else 0.0,
                "root_recall": root_tp / len(gold_roots) if gold_roots else None,
                "latency_ms": evaluation["strategies"]["rules"]["duration_ms"]}})
    report = {"artifact_type": "scenario_generated_synthetic_contract_score",
        "status": "completed" if len(scored) == 26 and len(seen) == 26 else "partial",
        "evaluation_scope": "scenario-generated synthetic contract",
        "host_compose_cases": 0, "production_generalization_claim": False,
        "cases": scored, "model_calls": 0,
        "summary": {
            "case_count": len(scored),
            "determinable_count": sum(1 for row in scored if "metrics" in row),
            "exact_root_set_count": sum(1 for row in scored if row.get("metrics", {}).get("exact_root_set")),
            "insufficient_count": sum(1 for row in scored if "abstained" in row),
            "insufficient_abstention_count": sum(1 for row in scored if row.get("abstained") is True),
            "evidence_precision": (
                sum(row["metrics"]["evidence_true_positive"] for row in scored if "metrics" in row)
                / sum(row["metrics"]["evidence_predicted"] for row in scored if "metrics" in row)
                if sum(row["metrics"]["evidence_predicted"] for row in scored if "metrics" in row) else 0.0),
            "evidence_recall": (
                sum(row["metrics"]["evidence_true_positive"] for row in scored if "metrics" in row)
                / sum(row["metrics"]["evidence_gold"] for row in scored if "metrics" in row)
                if sum(row["metrics"]["evidence_gold"] for row in scored if "metrics" in row) else None),
            "root_precision": (
                sum(row["metrics"]["root_true_positive"] for row in scored if "metrics" in row)
                / sum(row["metrics"]["root_predicted"] for row in scored if "metrics" in row)
                if sum(row["metrics"]["root_predicted"] for row in scored if "metrics" in row) else 0.0),
            "root_recall": (
                sum(row["metrics"]["root_true_positive"] for row in scored if "metrics" in row)
                / sum(row["metrics"]["root_gold"] for row in scored if "metrics" in row)
                if sum(row["metrics"]["root_gold"] for row in scored if "metrics" in row) else None),
            "rules_p95_ms": (sorted(row["metrics"]["latency_ms"] for row in scored if "metrics" in row)[
                max(0, math.ceil(0.95 * sum(1 for row in scored if "metrics" in row)) - 1)]
                if any("metrics" in row for row in scored) else None),
        }}
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def publish(score_path: Path, snapshot_dir: Path, agent_output_path: Path, output: Path) -> dict:
    scored = json.loads(score_path.read_text(encoding="utf-8"))
    index_path = snapshot_dir / "snapshot-index.json"
    index = json.loads(index_path.read_text(encoding="utf-8"))
    if scored.get("artifact_type") != "scenario_generated_synthetic_contract_score" or scored.get("status") != "completed":
        raise ValueError("public summary requires a completed synthetic contract score")
    result = {"schema_version": 1, "artifact_type": scored["artifact_type"],
        "evaluation_scope": "scenario-generated synthetic contract",
        "data_classification": "synthetic scenario",
        "metric_interpretation": "rules-only contract result; not agent accuracy or Compose/production evidence",
        "not_agent_accuracy": True, "status": scored["status"],
        "source_catalog_sha256": index["source_catalog_sha256"],
        "snapshot_bundle_sha256": hashlib.sha256(index_path.read_bytes()).hexdigest(),
        "agent_output_sha256": hashlib.sha256(agent_output_path.read_bytes()).hexdigest(),
        "snapshot_count": index["case_count"], "snapshot_generation": "injection_config_only",
        "host_compose_cases": 0, "production_generalization_claim": False,
        "model_calls": 0, "summary": scored["summary"]}
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="stage", required=True)
    gen = sub.add_parser("generate")
    gen.add_argument("--catalog", type=Path, default=CATALOG)
    gen.add_argument("--output-dir", type=Path, required=True)
    run = sub.add_parser("investigate")
    run.add_argument("--snapshot-dir", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    check = sub.add_parser("score")
    check.add_argument("--agent-output", type=Path, required=True)
    check.add_argument("--snapshot-dir", type=Path, required=True)
    check.add_argument("--catalog", type=Path, default=CATALOG)
    check.add_argument("--output", type=Path, required=True)
    pub = sub.add_parser("publish")
    pub.add_argument("--score", type=Path, required=True)
    pub.add_argument("--snapshot-dir", type=Path, required=True)
    pub.add_argument("--agent-output", type=Path, required=True)
    pub.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.stage == "generate":
            result = generate(_inside(args.catalog), _inside(args.output_dir))
        elif args.stage == "investigate":
            result = investigate(_inside(args.snapshot_dir), _inside(args.output))
        elif args.stage == "score":
            result = score(_inside(args.agent_output), _inside(args.snapshot_dir), _inside(args.catalog), _inside(args.output))
        else:
            result = publish(_inside(args.score), _inside(args.snapshot_dir), _inside(args.agent_output), _inside(args.output))
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        parser.error(f"stage failed: {type(exc).__name__}")
    print(json.dumps({"status": result.get("status", "frozen"), "cases": result.get("case_count", result.get("snapshot_count", len(result.get("cases", [])))),
        "model_calls": 0}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

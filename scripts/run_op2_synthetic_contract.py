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

from opspilot.synthetic_snapshot import SYNTHETIC_GENERATOR_VERSION, build_synthetic_snapshot, project_case_input
from opspilot.strategy_eval import evaluate_snapshot, score_case
from scripts.evaluate_lab import _gold_evidence

CATALOG = ROOT / "lab/scenarios/op1-case-catalog.json"


def _inside(path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(ROOT.resolve()):
        raise ValueError("artifact directory must stay inside repository")
    return resolved


def _config_sha(projected: dict) -> str:
    canonical = json.dumps(projected, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def generate(catalog_path: Path, output: Path, *, case_id: str | None = None,
             run_id: str | None = None) -> dict:
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    cases = catalog.get("cases", [])
    if len(cases) != 26:
        raise ValueError("expected 26 configured synthetic cases")
    matrix_run_id = run_id or str(uuid.uuid4())
    try:
        matrix_run_id = str(uuid.UUID(matrix_run_id))
    except (ValueError, AttributeError) as exc:
        raise ValueError("run ID must be a UUID") from exc
    projected_cases = [(index, project_case_input(case)) for index, case in enumerate(cases)]
    if case_id:
        projected_cases = [(index, item) for index, item in projected_cases if item["case_id"] == case_id]
        if len(projected_cases) != 1:
            raise ValueError("case ID must select exactly one configured case")
    config_bundle_sha = hashlib.sha256(json.dumps(
        [item for _, item in projected_cases], ensure_ascii=False, sort_keys=True,
        separators=(",", ":")).encode("utf-8")).hexdigest()
    output.mkdir(parents=True, exist_ok=False)
    rows = []
    base_time = datetime(2026, 12, 2, tzinfo=timezone.utc)
    for index, projected in projected_cases:
        case_run_id = f"{matrix_run_id}:{projected['case_id']}"
        start = (base_time + timedelta(minutes=index)).isoformat().replace("+00:00", "Z")
        source_config_sha = _config_sha(projected)
        snapshot = build_synthetic_snapshot(projected, start=start, run_id=case_run_id,
            source_config_sha256=source_config_sha)
        name = f"{projected['case_id']}.snapshot.json"
        data = (json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
        (output / name).write_bytes(data)
        case_output = f"reports/op2-repro-{projected['case_id']}"
        rows.append({"case_id": projected["case_id"], "run_id": case_run_id,
            "seed": snapshot["seed"], "window": snapshot["window"],
            "source_config_sha256": source_config_sha, "generator_version": SYNTHETIC_GENERATOR_VERSION,
            "snapshot": name, "snapshot_sha256": hashlib.sha256(data).hexdigest(),
            "reproduction_commands": [
                f"python scripts/run_op2_synthetic_contract.py generate --case-id {projected['case_id']} --run-id {matrix_run_id} --output-dir {case_output}/snapshots",
                f"python scripts/run_op2_synthetic_contract.py investigate --snapshot-dir {case_output}/snapshots --output {case_output}/agent-output.json",
                f"python scripts/run_op2_synthetic_contract.py score --agent-output {case_output}/agent-output.json --snapshot-dir {case_output}/snapshots --output {case_output}/score.json",
            ]})
    index = {"artifact_type": "scenario_generated_synthetic_contract", "status": "frozen",
        "generator_version": SYNTHETIC_GENERATOR_VERSION, "matrix_run_id": matrix_run_id,
        "source_config_bundle_sha256": config_bundle_sha,
        "case_count": len(rows), "host_compose_run": False, "model_calls": 0,
        "gold_separation": "snapshot_generation_reads_case_id_injection_window_only",
        "cases": rows}
    (output / "snapshot-index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return index


def investigate(snapshot_dir: Path, output: Path) -> dict:
    index = json.loads((snapshot_dir / "snapshot-index.json").read_text(encoding="utf-8"))
    if (index.get("artifact_type") != "scenario_generated_synthetic_contract"
            or index.get("generator_version") != SYNTHETIC_GENERATOR_VERSION
            or index.get("case_count") not in {1, 26}):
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
        if (snapshot.get("artifact_type") != "scenario_generated_synthetic_contract"
                or snapshot.get("generator_version") != SYNTHETIC_GENERATOR_VERSION
                or snapshot.get("case_id") != item.get("case_id")
                or snapshot.get("run_id") != item.get("run_id")
                or snapshot.get("seed") != item.get("seed")
                or snapshot.get("source_config_sha256") != item.get("source_config_sha256")
                or snapshot.get("window") != item.get("window")
                or snapshot.get("gold") is not None):
            raise ValueError("snapshot is not a gold-blind synthetic contract")
        start, end = snapshot["window"]["start"], snapshot["window"]["end"]
        source_results = {name: snapshot[name] for name in ("metrics", "logs", "traces", "deployments")}
        evaluation = evaluate_snapshot(item["case_id"], start, end, source_results,
            strategies=("rules",), retry_truncated=False)
        rows.append({"case_id": item["case_id"], "run_id": item["run_id"],
            "snapshot": item["snapshot"], "snapshot_sha256": item["snapshot_sha256"], "evaluation": evaluation})
    result = {"artifact_type": "scenario_generated_synthetic_contract_agent_output",
        "status": "completed", "matrix_run_id": index["matrix_run_id"], "model_calls": 0,
        "generator_version": index["generator_version"], "source_config_bundle_sha256": index["source_config_bundle_sha256"],
        "case_count": index["case_count"],
        "cases": rows}
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def score(agent_output_path: Path, snapshot_dir: Path, catalog_path: Path, output: Path) -> dict:
    agent = json.loads(agent_output_path.read_text(encoding="utf-8"))
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    if (agent.get("artifact_type") != "scenario_generated_synthetic_contract_agent_output"
            or agent.get("status") != "completed" or agent.get("model_calls") != 0):
        raise ValueError("independent scorer requires completed zero-call raw agent output")
    index = json.loads((snapshot_dir / "snapshot-index.json").read_text(encoding="utf-8"))
    if (agent.get("matrix_run_id") != index.get("matrix_run_id")
            or agent.get("case_count") != index.get("case_count")
            or len(agent.get("cases", [])) != index.get("case_count")):
        raise ValueError("agent output does not match frozen snapshot bundle")
    frozen_by_id = {item.get("case_id"): item for item in index.get("cases", [])}
    if len(frozen_by_id) != index.get("case_count"):
        raise ValueError("frozen bundle has duplicate or missing case bindings")
    by_id = {case["case_id"]: case for case in catalog["cases"]}
    try:
        projected_bundle = [project_case_input(by_id[item["case_id"]]) for item in index["cases"]]
    except (KeyError, ValueError) as exc:
        raise ValueError("frozen bundle case configuration cannot be revalidated") from exc
    canonical_bundle = json.dumps(projected_bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if hashlib.sha256(canonical_bundle).hexdigest() != index.get("source_config_bundle_sha256"):
        raise ValueError("frozen configuration bundle hash differs")
    scored = []
    seen: set[str] = set()
    for row in agent.get("cases", []):
        case = by_id.get(row.get("case_id"))
        if not case or case["case_id"] in seen:
            raise ValueError("agent output contains unknown or duplicate case")
        seen.add(case["case_id"])
        evaluation = row["evaluation"]
        frozen = frozen_by_id.get(case["case_id"])
        strategies = evaluation.get("strategies") if isinstance(evaluation, dict) else None
        if (not isinstance(strategies, dict) or not frozen or row.get("run_id") != frozen.get("run_id")
                or row.get("snapshot") != frozen.get("snapshot")
                or row.get("snapshot_sha256") != frozen.get("snapshot_sha256")
                or evaluation.get("case_id") != case["case_id"]
                or set(strategies) != {"rules"}
                or not isinstance(strategies.get("rules"), dict)
                or strategies["rules"].get("model_calls") != 0):
            raise ValueError("agent result does not match frozen case artifact")
        snapshot_path = (snapshot_dir / row["snapshot"]).resolve()
        if not snapshot_path.is_relative_to(snapshot_dir.resolve()) or not snapshot_path.is_file():
            raise ValueError("frozen snapshot required by independent scorer is missing")
        snapshot_raw = snapshot_path.read_bytes()
        if hashlib.sha256(snapshot_raw).hexdigest() != row.get("snapshot_sha256"):
            raise ValueError("scorer snapshot hash differs from agent result")
        snapshot = json.loads(snapshot_raw)
        projected = project_case_input(case)
        if (snapshot.get("source_config_sha256") != _config_sha(projected)
                or snapshot.get("generator_version") != index.get("generator_version")):
            raise ValueError("snapshot source config differs from independent catalog projection")
        source_results = {name: snapshot[name] for name in ("metrics", "logs", "traces", "deployments")}
        source_fingerprint = hashlib.sha256(json.dumps(source_results, ensure_ascii=False,
            sort_keys=True, default=str).encode("utf-8")).hexdigest()
        if (evaluation.get("snapshot_sha256") != source_fingerprint
                or evaluation.get("window") != frozen.get("window")):
            raise ValueError("agent evaluation fingerprint or window differs from frozen input")
        if case["class"] == "insufficient":
            prediction = evaluation["strategies"]["rules"]["prediction"]
            scored.append({"case_id": case["case_id"], "status": "completed",
                "case_class": "insufficient",
                "abstained": prediction.get("status") == "insufficient_evidence",
                "false_claim": bool(prediction.get("root_causes")),
                "prediction": prediction,
                "reproduction_commands": next(item["reproduction_commands"] for item in index["cases"]
                    if item["case_id"] == case["case_id"])})
            continue
        gold = _gold_evidence(case["root_causes"], source_results)
        result = score_case(evaluation, case["root_causes"], gold)
        prediction = evaluation["strategies"]["rules"]["prediction"].get("root_causes", [])
        predicted_roots, gold_roots = set(prediction), set(case["root_causes"])
        root_tp = len(predicted_roots & gold_roots)
        scored.append({"case_id": case["case_id"], "status": "completed",
            "case_class": "determinable",
            "abstained": evaluation["strategies"]["rules"]["prediction"].get("status") == "insufficient_evidence",
            "wrong_root_case": bool(predicted_roots - gold_roots),
            "metrics": {**result["strategies"]["rules"]["metrics"],
                "root_true_positive": root_tp, "root_predicted": len(predicted_roots),
                "root_gold": len(gold_roots),
                "root_precision": root_tp / len(predicted_roots) if predicted_roots else 0.0,
                "root_recall": root_tp / len(gold_roots) if gold_roots else None,
                "latency_ms": evaluation["strategies"]["rules"]["duration_ms"]},
            "reproduction_commands": next(item["reproduction_commands"] for item in index["cases"]
                if item["case_id"] == case["case_id"])})
    failure_cases = [row["case_id"] for row in scored if
        (row.get("case_class") == "determinable" and not row.get("metrics", {}).get("exact_root_set")) or
        (row.get("case_class") == "insufficient" and not row.get("abstained"))]
    determinable_rows = [row for row in scored if row.get("case_class") == "determinable"]
    insufficient_rows = [row for row in scored if row.get("case_class") == "insufficient"]
    per_class = {
        "determinable": {
            "case_count": len(determinable_rows),
            "exact_root_set_count": sum(bool(row["metrics"]["exact_root_set"]) for row in determinable_rows),
            "exact_root_set_rate": (sum(bool(row["metrics"]["exact_root_set"]) for row in determinable_rows) / len(determinable_rows)
                if determinable_rows else None),
            "abstention_count": sum(bool(row["abstained"]) for row in determinable_rows),
            "abstention_rate": (sum(bool(row["abstained"]) for row in determinable_rows) / len(determinable_rows)
                if determinable_rows else None),
            "wrong_root_case_count": sum(bool(row["wrong_root_case"]) for row in determinable_rows),
            "wrong_root_case_rate": (sum(bool(row["wrong_root_case"]) for row in determinable_rows) / len(determinable_rows)
                if determinable_rows else None),
        },
        "insufficient": {
            "case_count": len(insufficient_rows),
            "correct_abstention_count": sum(bool(row["abstained"]) for row in insufficient_rows),
            "correct_abstention_rate": (sum(bool(row["abstained"]) for row in insufficient_rows) / len(insufficient_rows)
                if insufficient_rows else None),
            "false_claim_count": sum(bool(row["false_claim"]) for row in insufficient_rows),
            "false_claim_rate": (sum(bool(row["false_claim"]) for row in insufficient_rows) / len(insufficient_rows)
                if insufficient_rows else None),
        },
    }
    expected_count = index["case_count"]
    report = {"artifact_type": "scenario_generated_synthetic_contract_score",
        "status": "completed" if len(scored) == expected_count and len(seen) == expected_count else "partial",
        "evaluation_scope": "scenario-generated synthetic contract",
        "generator_version": index["generator_version"],
        "source_config_bundle_sha256": index["source_config_bundle_sha256"],
        "failure_cases": failure_cases,
        "host_compose_cases": 0, "production_generalization_claim": False,
        "cases": scored, "model_calls": 0,
        "summary": {
            "case_count": len(scored), "failure_case_count": len(failure_cases),
            "per_class": per_class,
            "determinable_count": sum(1 for row in scored if "metrics" in row),
            "exact_root_set_count": sum(1 for row in scored if row.get("metrics", {}).get("exact_root_set")),
            "insufficient_count": len(insufficient_rows),
            "insufficient_abstention_count": sum(1 for row in insufficient_rows if row.get("abstained") is True),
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


def publish(score_path: Path, snapshot_dir: Path, agent_output_path: Path, output: Path,
            baseline_report_path: Path | None = None) -> dict:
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
        "generator_version": index["generator_version"],
        "source_config_bundle_sha256": index["source_config_bundle_sha256"],
        "snapshot_bundle_sha256": hashlib.sha256(index_path.read_bytes()).hexdigest(),
        "agent_output_sha256": hashlib.sha256(agent_output_path.read_bytes()).hexdigest(),
        "snapshot_count": index["case_count"], "snapshot_generation": "injection_config_only",
        "failure_case_count": scored["summary"]["failure_case_count"],
        "host_compose_cases": 0, "production_generalization_claim": False,
        "model_calls": 0, "summary": scored["summary"]}
    if baseline_report_path and baseline_report_path.is_file():
        baseline = json.loads(baseline_report_path.read_text(encoding="utf-8"))
        prior_summary = baseline.get("summary", {})
        result["version_comparison"] = {
            "baseline_generator_version": baseline.get("generator_version"),
            "baseline_metrics": {key: prior_summary.get(key) for key in (
                "exact_root_set_count", "root_precision", "root_recall",
                "evidence_precision", "evidence_recall", "insufficient_abstention_count")},
            "baseline_per_class": prior_summary.get("per_class", "not_recorded_in_v1"),
            "current_generator_version": index["generator_version"],
            "current_metrics": {key: scored["summary"].get(key) for key in (
                "exact_root_set_count", "root_precision", "root_recall",
                "evidence_precision", "evidence_recall", "insufficient_abstention_count", "per_class")},
        }
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="stage", required=True)
    gen = sub.add_parser("generate")
    gen.add_argument("--catalog", type=Path, default=CATALOG)
    gen.add_argument("--output-dir", type=Path, required=True)
    gen.add_argument("--case-id", help="generate only one determinable or insufficient synthetic case")
    gen.add_argument("--run-id", help="fixed UUID for deterministic per-case reproduction")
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
    pub.add_argument("--baseline-report", type=Path)
    args = parser.parse_args()
    try:
        if args.stage == "generate":
            result = generate(_inside(args.catalog), _inside(args.output_dir),
                case_id=args.case_id, run_id=args.run_id)
        elif args.stage == "investigate":
            result = investigate(_inside(args.snapshot_dir), _inside(args.output))
        elif args.stage == "score":
            result = score(_inside(args.agent_output), _inside(args.snapshot_dir), _inside(args.catalog), _inside(args.output))
        else:
            baseline_path = _inside(args.baseline_report) if args.baseline_report else None
            result = publish(_inside(args.score), _inside(args.snapshot_dir), _inside(args.agent_output),
                _inside(args.output), baseline_report_path=baseline_path)
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        parser.error(f"stage failed: {type(exc).__name__}")
    print(json.dumps({"status": result.get("status", "frozen"), "cases": result.get("case_count", result.get("snapshot_count", len(result.get("cases", [])))),
        "model_calls": 0}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

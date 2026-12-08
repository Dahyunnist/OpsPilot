"""Offline paired ablation of S15 routes with deterministic, non-agent mocks."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import inspect
import json
import math
import platform
import statistics
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from opspilot.cli import load_incidents  # noqa: E402
from opspilot.investigator import investigate  # noqa: E402
from opspilot.routing import select_route  # noqa: E402
from opspilot.run_manifest import build_op_run_manifest, validate_op_run_artifact  # noqa: E402

STRATEGIES = ("rules", "single", "always-multi", "auto")
QUERY_BUDGET = 8
MAX_ROWS = 100
SCORER_VERSION = "s15-mock-scorer-v1"
MOCK_POLICY_VERSION = "s15-mock-policies-v1"
SOURCE_FILES = {
    "evaluator": Path(__file__),
    "investigator": ROOT / "opspilot" / "investigator.py",
    "routing": ROOT / "opspilot" / "routing.py",
    "incident_loader": ROOT / "opspilot" / "cli.py",
}
FROZEN_TEST_HASHES = {
    "manifest_sha256": "4544ae9a7d48b760db9323633a00d50b9bfb29f1d55918b84518a951f1afdc4f",
    "data_sha256": "78d0b6576a39ac7c8475442511b01d70707014113b014da2d01c95fa3f940efd",
    "labels_sha256": "223bc0e4c9f4d61f838da36324b2477c8eb97caf8c08ee38ee299bf52c5df9e1",
}
CAUSE_NAMES = {
    "database connection pool exhausted": "pool_exhaustion",
    "deployment introduced invalid order service configuration": "config_error",
    "downstream service exceeded request timeout": "downstream_timeout",
}


def _frozen_manifest_sha256(manifest_bytes: bytes) -> str:
    """Hash frozen manifest using its original CRLF convention across checkouts."""
    normalized_lf = manifest_bytes.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    canonical_crlf = normalized_lf.replace(b"\n", b"\r\n")
    return hashlib.sha256(canonical_crlf).hexdigest()


def _canonical_text_sha256(payload: bytes) -> str:
    """Hash text artifacts with LF endings so Windows checkout conversion is stable."""
    normalized = payload.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(normalized).hexdigest()


def _load_frozen_cases(benchmark_dir: Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any]]:
    manifest_path = benchmark_dir / "manifest.json"
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    split_manifest = manifest["splits"]["test"]
    data_path = benchmark_dir / "test.jsonl"
    labels_path = benchmark_dir / "labels" / "test.json"
    actual_hashes = {
        "manifest_sha256": _frozen_manifest_sha256(manifest_bytes),
        "data_sha256": _canonical_text_sha256(data_path.read_bytes()),
        "labels_sha256": _canonical_text_sha256(labels_path.read_bytes()),
    }
    split_keys = ("data_sha256", "labels_sha256")
    if actual_hashes != FROZEN_TEST_HASHES or any(split_manifest.get(key) != actual_hashes[key] for key in split_keys):
        raise ValueError("frozen S15 test inputs changed; refusing paired comparison")
    incidents = load_incidents(data_path)
    labels = json.loads(labels_path.read_text(encoding="utf-8"))["labels"]
    label_by_id = {item["incident_id"]: item for item in labels}
    if set(incidents) != set(label_by_id):
        raise ValueError("frozen incidents and independent truth labels do not match")
    return incidents, label_by_id, {"manifest": manifest, **actual_hashes}


def _dataset_audit(incidents: dict[str, dict[str, Any]], labels: dict[str, dict[str, Any]]) -> dict[str, Any]:
    families: dict[str, dict[str, Any]] = {}
    sources = ("metrics", "logs", "traces", "deployments")
    for incident_id, incident in incidents.items():
        family = labels[incident_id]["scenario_family"]
        item = families.setdefault(family, {"cases": 0, "causes": {}, "source_case_counts": {source: 0 for source in sources}})
        item["cases"] += 1
        for cause in labels[incident_id].get("active_causes", []):
            item["causes"][cause] = item["causes"].get(cause, 0) + 1
        for source in sources:
            if incident.get("signals", {}).get(source):
                item["source_case_counts"][source] += 1
    return {
        "provenance": "synthetic records authored from OpsPilot incident contract and OpenTelemetry conventions; no production or copied incident data",
        "mechanism_case_counts": {family: value["cases"] for family, value in sorted(families.items())},
        "mechanism_profiles": families,
        "available_sources": list(sources),
        "truth_storage": "separate labels/test.json; SHA-256 bound in benchmark manifest",
        "truth_use": "joined after strategy prediction for scoring; never passed to investigator or route policy",
    }


def _candidate_predictions(report: dict[str, Any], available: set[str], limit: int) -> tuple[list[str], list[str]]:
    ranked: list[str] = []
    evidence: list[str] = []
    for item in report.get("hypotheses", []):
        cause = item.get("hypothesis_id")
        support = [ref for ref in item.get("strong_support", []) if ref in available]
        if isinstance(cause, str) and support and cause not in ranked:
            ranked.append(cause)
            evidence.extend(ref for ref in support if ref not in evidence)
            if len(ranked) == limit:
                break
    return ranked, evidence


def _predict(strategy: str, report: dict[str, Any], available: set[str]) -> tuple[list[str], list[str], str | None]:
    selected_route = None
    if strategy == "rules":
        conclusion = CAUSE_NAMES.get(report.get("conclusion"))
        if not conclusion:
            return [], [], None
        hypothesis = next((item for item in report.get("hypotheses", []) if item.get("hypothesis_id") == conclusion), {})
        evidence = [ref for ref in hypothesis.get("support", []) if ref in available]
        return [conclusion], evidence, None
    if strategy == "single":
        ranked, evidence = _candidate_predictions(report, available, 1)
        return ranked, evidence, "single"
    if strategy == "always-multi":
        ranked, evidence = _candidate_predictions(report, available, 3)
        return ranked, evidence, "multi"
    if strategy == "auto":
        selected_route, _ = select_route(report)
        if selected_route == "rules":
            ranked, evidence, _ = _predict("rules", report, available)
            return ranked, evidence, selected_route
        ranked, evidence = _candidate_predictions(report, available, 3 if selected_route == "multi-agent" else 1)
        return ranked, evidence, selected_route
    raise ValueError(f"unknown strategy: {strategy}")


def _summarize(cases: list[dict[str, Any]]) -> dict[str, Any]:
    decided = [case for case in cases if case["truth"]["decidable"]]
    insufficient = [case for case in cases if not case["truth"]["decidable"]]
    exact = top1 = top3 = recalled = active_total = 0
    false_positive_causes = predicted_causes = false_positive_cases = 0
    gold: set[str] = set()
    cited: set[str] = set()
    for case in decided:
        active = set(case["truth"].get("active_causes", []))
        predicted = case["prediction"]["root_causes"]
        exact += set(predicted) == active
        top1 += bool(predicted and predicted[0] in active)
        top3 += bool(set(predicted[:3]) & active)
        recalled += len(set(predicted[:3]) & active)
        active_total += len(active)
        false = set(predicted) - active
        false_positive_causes += len(false)
        predicted_causes += len(predicted)
        false_positive_cases += bool(false)
        gold.update(case["truth"].get("gold_evidence_ids", []))
        cited.update(case["prediction"]["evidence_ids"])
    latencies = [case["duration_ms"] for case in cases]
    ordered = sorted(latencies)
    p95 = ordered[min(len(ordered) - 1, math.ceil(len(ordered) * 0.95) - 1)] if ordered else None
    return {
        "decidable_cases": len(decided),
        "root_cause_set_exact": {"correct": exact, "total": len(decided), "rate": exact / len(decided) if decided else None},
        "top1_active_cause": {"correct": top1, "total": len(decided), "rate": top1 / len(decided) if decided else None},
        "top3_active_cause": {"correct": top3, "total": len(decided), "rate": top3 / len(decided) if decided else None},
        "active_cause_recall_at_3": {"recalled": recalled, "total": active_total, "rate": recalled / active_total if active_total else None},
        "false_positives": {"causes": false_positive_causes, "cases": false_positive_cases,
                            "cause_rate": false_positive_causes / predicted_causes if predicted_causes else 0.0},
        "false_certainty": sum(bool(case["prediction"]["root_causes"]) for case in insufficient),
        "insufficient_evidence_abstentions": sum(not case["prediction"]["root_causes"] for case in insufficient),
        "evidence_precision": len(cited & gold) / len(cited) if cited else None,
        "evidence_recall": len(cited & gold) / len(gold) if gold else None,
        "estimated_cost_usd": 0.0,
        "model_calls": 0,
        "latency_ms": {"mean_local_runner": round(statistics.mean(latencies), 3) if latencies else None,
                       "p95_local_runner": round(p95, 3) if p95 is not None else None},
        "cancellations": sum(case["status"] == "cancelled" for case in cases),
        "timeouts": sum(case["status"] == "timed_out" for case in cases),
        "failures": sum(case["status"] == "failed" for case in cases),
        "query_budget": {"exhausted_cases": sum(case["query_budget_exhausted"] for case in cases),
                         "max_queries": max((case["query_count"] for case in cases), default=0),
                         "total_queries": sum(case["query_count"] for case in cases)},
    }


def _reproducibility_digest(benchmark: dict[str, Any], parameters: dict[str, Any],
                            summaries: dict[str, dict[str, Any]],
                            cases: dict[str, list[dict[str, Any]]],
                            code_hashes: dict[str, str], python_version: str) -> str:
    stable_summaries = {
        strategy: {key: value for key, value in summary.items() if key != "latency_ms"}
        for strategy, summary in summaries.items()
    }
    stable_cases = {
        strategy: [{"incident_id": case["incident_id"], "status": case["status"],
                    "query_budget_exhausted": case["query_budget_exhausted"],
                    "query_count": case["query_count"],
                    "failure_reason": case.get("failure_reason"),
                    "trajectory": case["trajectory"],
                    "truth": {"decidable": case["truth"]["decidable"],
                              "active_causes": case["truth"]["active_causes"]},
                    "prediction": case["prediction"], "selected_route": case["selected_route"]}
                   for case in rows]
        for strategy, rows in cases.items()
    }
    payload = {"benchmark": {"manifest_sha256": benchmark["manifest_sha256"],
                              "data_sha256": benchmark["data_sha256"],
                              "labels_sha256": benchmark["labels_sha256"]},
               "parameters": parameters, "code_sha256": code_hashes,
               "python_version": python_version, "summaries": stable_summaries, "cases": stable_cases}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def evaluate(benchmark_dir: Path | None = None, injected_faults: dict[tuple[str, str], str] | None = None,
             query_budget: int = QUERY_BUDGET) -> dict[str, Any]:
    if not isinstance(query_budget, int) or isinstance(query_budget, bool) or not 1 <= query_budget <= 12:
        raise ValueError("query_budget must be an integer from 1 to 12")
    data_dir = benchmark_dir or ROOT / "data" / "causal-benchmark"
    incidents, label_by_id, frozen = _load_frozen_cases(data_dir)
    faults = injected_faults or {}
    if any(strategy not in STRATEGIES or incident_id not in incidents or fault not in {"cancel", "timeout", "failure"}
           for (strategy, incident_id), fault in faults.items()):
        raise ValueError("mock faults require a known strategy, frozen incident ID, and cancel/timeout/failure outcome")
    paired: dict[str, list[dict[str, Any]]] = {strategy: [] for strategy in STRATEGIES}
    failed_samples: list[dict[str, Any]] = []
    for incident_id in sorted(incidents):
        incident = incidents[incident_id]
        report = investigate(incident, max_rows=MAX_ROWS, query_budget=query_budget)
        available = {row["record_id"] for records in incident["signals"].values() for row in records}
        for strategy in STRATEGIES:
            started = time.perf_counter()
            fault = faults.get((strategy, incident_id))
            if fault in {"cancel", "timeout", "failure"}:
                status = {"cancel": "cancelled", "timeout": "timed_out", "failure": "failed"}[fault]
                case = {"incident_id": incident_id, "status": status,
                        "prediction": {"root_causes": [], "evidence_ids": []},
                        "selected_route": None, "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                        "query_budget_exhausted": report["query_budget_exhausted"],
                        "query_count": report["cost"]["query_count"], "failure_reason": f"injected_{fault}",
                        "trajectory": [{"event": "mock_" + fault, "query_count": report["cost"]["query_count"],
                                        "query_budget": query_budget,
                                        "query_budget_exhausted": report["query_budget_exhausted"]}]}
            else:
                predicted, evidence, selected_route = _predict(strategy, report, available)
                case = {"incident_id": incident_id, "status": "completed",
                        "prediction": {"root_causes": predicted, "evidence_ids": evidence},
                        "selected_route": selected_route,
                        "query_budget_exhausted": report["query_budget_exhausted"],
                        "query_count": report["cost"]["query_count"],
                        "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                        "trajectory": [{"event": "investigated", "query_count": report["cost"]["query_count"],
                                        "query_budget": query_budget,
                                        "query_budget_exhausted": report["query_budget_exhausted"]},
                                       {"event": "mock_prediction_completed", "route": selected_route}]}
            label = label_by_id[incident_id]
            truth = {"decidable": label["decidable"], "active_causes": label.get("active_causes", []),
                     "gold_evidence_ids": label.get("gold_evidence_ids", [])}
            # Join independent truth only after prediction; strategies receive no labels.
            case["truth"] = truth
            paired[strategy].append(case)
            if case["status"] != "completed":
                failure_reason = {"cancelled": "mock_cancelled", "timed_out": "mock_timeout",
                                  "failed": "mock_execution_failure"}[case["status"]]
            elif truth["decidable"] and set(case["prediction"]["root_causes"]) != set(truth.get("active_causes", [])):
                failure_reason = "root_cause_set_mismatch"
            elif not truth["decidable"] and case["prediction"]["root_causes"]:
                failure_reason = "false_certainty"
            else:
                failure_reason = None
            if failure_reason:
                case["failure_reason"] = failure_reason
                case["trajectory"].append({"event": "evaluation_failure", "reason": failure_reason})
                failed_samples.append({"strategy": strategy, "incident_id": incident_id, "status": case["status"],
                                      "failure_reason": failure_reason,
                                      "trajectory": case["trajectory"],
                                      "query_count": case["query_count"],
                                      "query_budget_exhausted": case["query_budget_exhausted"],
                                      "truth": {"decidable": truth["decidable"], "active_causes": truth["active_causes"]},
                                      "prediction": case["prediction"], "selected_route": case["selected_route"]})
    expected_ids = set(incidents)
    if any({case["incident_id"] for case in cases} != expected_ids for cases in paired.values()):
        raise RuntimeError("paired strategies did not evaluate identical frozen cases")
    parameters = {
        "split": "test", "max_rows_per_source": MAX_ROWS, "query_budget": query_budget,
        "strategies": list(STRATEGIES),
        "scorer_version": SCORER_VERSION, "mock_policy_version": MOCK_POLICY_VERSION,
        "mock_policies": {
            "rules": "use deterministic investigation conclusion and support",
            "single": "first positive strong-support candidate",
            "always-multi": "up to three positive strong-support candidates",
            "auto": "select_route; rules retains rules result; selected model routes use corresponding mock candidate count",
        },
        "model_calls": 0, "estimated_cost_usd": 0.0,
        "truth_access": "post_prediction_scoring_only",
        "injected_faults": [{"strategy": strategy, "incident_id": incident_id, "outcome": fault}
                            for (strategy, incident_id), fault in sorted(faults.items())],
    }
    summaries = {strategy: _summarize(cases) for strategy, cases in paired.items()}
    code_hashes = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in SOURCE_FILES.items()}
    python_version = platform.python_version()
    route_counts = {
        strategy: {
            route: sum((case["selected_route"] or "rules") == route for case in cases)
            for route in sorted({case["selected_route"] or "rules" for case in cases})
        }
        for strategy, cases in paired.items()
    }
    return {
        "evaluation": "s15_offline_mock_paired_ablation_v1",
        "runner": "deterministic_mock_no_model_calls",
        "benchmark": frozen,
        "parameters": parameters,
        "code_sha256": code_hashes,
        "python_version": python_version,
        "deterministic_result_sha256": _reproducibility_digest(
            frozen, parameters, summaries, paired, code_hashes, python_version),
        "latency_note": "Observed local runner wall time varies by execution and is excluded from deterministic_result_sha256; it is not model or end-to-end latency.",
        "strategies": list(STRATEGIES),
        "case_count_per_strategy": len(incidents),
        "route_counts": route_counts,
        "dataset_audit": _dataset_audit(incidents, label_by_id),
        "metric_definitions": {
            "root_cause_set_exact": "predicted cause set equals independent active_causes, among decidable cases",
            "top1_active_cause": "first predicted cause belongs to active_causes, among decidable cases",
            "top3_active_cause": "at least one active cause appears in first three predictions, among decidable cases",
            "active_cause_recall_at_3": "micro recall over all independent active causes, among decidable cases",
            "false_positives": "predicted causes outside active_causes; cause_rate denominator is all predicted causes",
            "false_certainty": "number of insufficient-evidence cases with any predicted cause",
            "insufficient_evidence_abstentions": "number of insufficient-evidence cases with no predicted cause",
            "evidence_precision_recall": "micro set precision/recall against independent gold_evidence_ids, among decidable cases",
            "estimated_cost_usd": "always zero: runner makes no model/provider calls; not an agent cost estimate",
            "latency_ms": "observed local deterministic runner wall time; not model or end-to-end latency and excluded from reproducibility fingerprint",
            "cancellations_timeouts_failures": "counts of explicitly injected mock outcomes; default run injects none",
            "query_budget": "per-strategy exhausted case count, maximum queries, and total investigator queries",
            "truth_isolation": "strategy predictions are produced before labels join for scoring; mock runner makes no model calls",
        },
        "summaries": summaries,
        "cases": paired,
        "failure_samples": failed_samples,
        "interpretation": "Harness mechanics and route-policy behavior only. Mock predictions are not Agent outputs or evidence of model quality.",
    }


def build_s15_op_manifest(result: dict[str, Any], *, started_at: str, ended_at: str,
                          run_id: str, trace_id: str, git_sha: str | None = None) -> dict[str, Any]:
    """Bind actual S15 evaluation inputs, scorer, parameters, and outputs."""
    commit_sha = git_sha or subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    scorer_sha = hashlib.sha256(inspect.getsource(_summarize).encode("utf-8")).hexdigest()
    return build_op_run_manifest(
        project="OpsPilot", run_id=run_id, evaluation_id=result["evaluation"],
        dataset_id=result["benchmark"]["manifest"]["benchmark_id"],
        dataset_sha256=result["benchmark"]["data_sha256"],
        truth_sha256=result["benchmark"]["labels_sha256"], split=result["parameters"]["split"],
        evaluator_sha256=result["code_sha256"]["evaluator"],
        result_fingerprint_sha256=result["deterministic_result_sha256"],
        git_sha=commit_sha, model_id="none", prompt_sha=None, tool_schema_sha=None,
        runtime_digest=None, max_steps=result["parameters"]["query_budget"], max_tokens=None, scorer_sha=scorer_sha,
        gold_source="independent", cost_usd_estimate=0.0, trace_id=trace_id,
        started_at=started_at, ended_at=ended_at, parameters=result["parameters"],
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline deterministic mock paired ablation for S15")
    parser.add_argument("--benchmark-dir", type=Path, default=ROOT / "data" / "causal-benchmark")
    parser.add_argument("--output", type=Path, default=ROOT / "reports" / "s15-offline-mock-ablation.json")
    parser.add_argument("--failures-output", type=Path, default=ROOT / "reports" / "s15-offline-mock-ablation-failures.json")
    parser.add_argument("--inject-cancel", action="append", default=[], metavar="STRATEGY:INCIDENT_ID")
    parser.add_argument("--inject-timeout", action="append", default=[], metavar="STRATEGY:INCIDENT_ID")
    parser.add_argument("--inject-failure", action="append", default=[], metavar="STRATEGY:INCIDENT_ID")
    args = parser.parse_args()
    faults = {}
    for value in args.inject_cancel:
        strategy, separator, incident_id = value.partition(":")
        if not separator or strategy not in STRATEGIES:
            parser.error("--inject-cancel must be STRATEGY:INCIDENT_ID")
        faults[(strategy, incident_id)] = "cancel"
    for value in args.inject_timeout:
        strategy, separator, incident_id = value.partition(":")
        if not separator or strategy not in STRATEGIES:
            parser.error("--inject-timeout must be STRATEGY:INCIDENT_ID")
        faults[(strategy, incident_id)] = "timeout"
    for value in args.inject_failure:
        strategy, separator, incident_id = value.partition(":")
        if not separator or strategy not in STRATEGIES:
            parser.error("--inject-failure must be STRATEGY:INCIDENT_ID")
        faults[(strategy, incident_id)] = "failure"
    started_at = datetime.now(timezone.utc).isoformat()
    result = evaluate(args.benchmark_dir, faults)
    ended_at = datetime.now(timezone.utc).isoformat()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = {key: value for key, value in result.items() if key not in {"cases", "failure_samples"}}
    report["failure_sample_count"] = len(result["failure_samples"])
    report["op_run_manifest"] = build_s15_op_manifest(
        result, started_at=started_at, ended_at=ended_at,
        run_id=str(uuid.uuid4()), trace_id=str(uuid.uuid4()),
    )
    manifest_errors = validate_op_run_artifact(report, is_new_run=True)
    if manifest_errors:
        raise ValueError("refusing to write unmanifested OP run: " + "; ".join(manifest_errors))
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    args.failures_output.parent.mkdir(parents=True, exist_ok=True)
    args.failures_output.write_text(json.dumps(result["failure_samples"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"case_count_per_strategy": result["case_count_per_strategy"], "summaries": result["summaries"],
                      "failure_samples": len(result["failure_samples"])}, ensure_ascii=False, indent=2))
    print(f"output={args.output}")
    print(f"failures_output={args.failures_output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

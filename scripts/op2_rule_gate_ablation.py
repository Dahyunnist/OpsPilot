"""Offline, gold-after-prediction sensitivity check for rules-only gate conditions."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.op1_case_catalog import validate_catalog

VARIANTS = ("baseline", "without_source_gate", "without_support_gate", "without_counterevidence_gate")


def build_predictions(agent: dict[str, Any], snapshots: dict[str, Any]) -> dict[str, Any]:
    if agent.get("model_calls") != 0 or agent.get("case_count") != 26 or snapshots.get("case_count") != 26:
        raise ValueError("expected 26-case zero-model frozen inputs")
    frozen = {row["case_id"]: row for row in snapshots["cases"]}
    rows = []
    for row in agent["cases"]:
        cid = row["case_id"]
        if cid not in frozen or row["snapshot_sha256"] != frozen[cid]["snapshot_sha256"]:
            raise ValueError("agent output differs from frozen snapshot hash")
        hypotheses = row["evaluation"]["rules_diagnostic"]["hypotheses"]
        variants = {}
        for variant in VARIANTS:
            roots = []
            for h in hypotheses:
                sources, support = len(h["independent_sources"]), len(h["support"])
                no_counter = not h["against"]
                causal = h["id"] != "payment_dependency_timeout" or bool(h.get("causal_links"))
                passes = (
                    (variant == "without_source_gate" or sources >= 2)
                    and (variant == "without_support_gate" or support >= 2)
                    and (variant == "without_counterevidence_gate" or no_counter)
                    and causal and h["score"] >= 0.55
                )
                if variant == "baseline":
                    passes = h["confidence"] == "high" and h["score"] >= 0.55
                if passes:
                    roots.append(h["id"])
            variants[variant] = {"root_causes": roots, "abstained": not bool(roots)}
        rows.append({"case_id": cid, "snapshot_sha256": row["snapshot_sha256"], "variants": variants})
    bundle_sha = hashlib.sha256("".join(row["snapshot_sha256"] for row in rows).encode("ascii")).hexdigest()
    return {"artifact_type": "synthetic_rules_gate_ablation_predictions", "model_calls": 0,
            "snapshot_bundle_sha256": bundle_sha, "cases": rows}


def score_predictions(predictions: dict[str, Any], catalog: dict[str, Any]) -> dict[str, Any]:
    if validate_catalog(catalog):
        raise ValueError("catalog failed validation")
    gold = {row["case_id"]: row for row in catalog["cases"]}
    if len(predictions.get("cases", [])) != 26 or {r["case_id"] for r in predictions["cases"]} != set(gold):
        raise ValueError("prediction cases do not match 26-case catalog")
    summary = {}
    rows = []
    for variant in VARIANTS:
        tp = fp = fn = abstain = exact = 0
        for row in predictions["cases"]:
            case = gold[row["case_id"]]
            pred = set(row["variants"][variant]["root_causes"])
            expected = set(case.get("root_causes", [])) if case["class"] == "determinable" else set()
            tp += len(pred & expected); fp += len(pred - expected); fn += len(expected - pred)
            abstain += int(not pred)
            exact += int(case["class"] == "determinable" and pred == expected)
            rows.append({"case_id": row["case_id"], "snapshot_sha256": row["snapshot_sha256"],
                         "variant": variant, "predicted_roots": sorted(pred), "abstained": not pred})
        summary[variant] = {"tp": tp, "fp": fp, "fn": fn, "abstentions": abstain,
                            "exact_determinable": exact}
    return {"artifact_type": "synthetic_rules_gate_ablation_score", "summary": summary, "cases": rows}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    stages = p.add_subparsers(dest="stage", required=True)
    predict = stages.add_parser("predict")
    predict.add_argument("--agent", type=Path, required=True)
    predict.add_argument("--snapshot-index", type=Path, required=True)
    predict.add_argument("--output", type=Path, required=True)
    run = stages.add_parser("run")
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--run-id", required=True)
    score = stages.add_parser("score")
    score.add_argument("--predictions", type=Path, required=True)
    score.add_argument("--output", type=Path, required=True)
    score.add_argument("--catalog", type=Path, default=ROOT / "lab/scenarios/op1-case-catalog.json")
    args = p.parse_args()
    if args.stage == "run":
        output_root = (ROOT.parent / ".tmp").resolve()
        output = args.output.resolve()
        if output_root not in output.parents or output.exists():
            p.error("run output must be a new file under E:\\job\\.tmp")
        output_root.mkdir(parents=True, exist_ok=True)
        from scripts.run_op2_synthetic_contract import generate, investigate
        with tempfile.TemporaryDirectory(prefix="op2-gate-ablation-") as temp:
            temp_root = Path(temp)
            snapshot_dir = temp_root / "snapshots"
            index = generate(ROOT / "lab/scenarios/op1-case-catalog.json", snapshot_dir,
                             run_id=args.run_id)
            agent_path = temp_root / "agent.json"
            agent = investigate(snapshot_dir, agent_path)
            predictions = build_predictions(agent, index)
            prediction_path = temp_root / "predictions-frozen.json"
            prediction_path.write_text(json.dumps(predictions, ensure_ascii=False), encoding="utf-8")
            score = score_predictions(json.loads(prediction_path.read_text(encoding="utf-8")),
                json.loads((ROOT / "lab/scenarios/op1-case-catalog.json").read_text(encoding="utf-8")))
            result = {"artifact_type": "synthetic_rules_gate_ablation", "run_id": args.run_id,
                "evaluation_scope": "scenario-generated synthetic contract; not Compose evidence",
                "generator_version": index["generator_version"],
                "source_config_bundle_sha256": index["source_config_bundle_sha256"],
                "snapshot_bundle_sha256": predictions["snapshot_bundle_sha256"],
                "model_calls": 0, "summary": score["summary"],
                "cases": [{**pred, "scores": [row for row in score["cases"] if row["case_id"] == pred["case_id"]]}
                    for pred in predictions["cases"]]}
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({"cases": 26, "variants": 4, "model_calls": 0,
                          "snapshot_bundle_sha256": result["snapshot_bundle_sha256"]}))
        return 0
    if args.stage == "predict":
        result = build_predictions(json.loads(args.agent.read_text(encoding="utf-8")),
                                   json.loads(args.snapshot_index.read_text(encoding="utf-8")))
    else:
        result = score_predictions(json.loads(args.predictions.read_text(encoding="utf-8")),
                                   json.loads(args.catalog.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"cases": len(result["cases"]) // (4 if args.stage == "score" else 1),
        "stage": args.stage, "model_calls": 0}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

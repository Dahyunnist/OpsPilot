"""Re-score frozen OpsPilot cases with deterministic rules only; never calls a model."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from opspilot.strategy_eval import evaluate_snapshot


ROOT = Path(__file__).resolve().parents[1]
SOURCE_REPORT = ROOT / "reports/op3-three-case-model-aa508aad-f009-4cc4-baed-6b3043050bca.json"
OUTPUT = ROOT / "reports/op3-rules-correlation-recheck-2026-12-10.json"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run() -> dict:
    if OUTPUT.exists():
        raise FileExistsError(f"refusing to overwrite {OUTPUT}")
    source_bytes = SOURCE_REPORT.read_bytes()
    source = json.loads(source_bytes)
    cases = []
    for row in source["per_case"]:
        frozen_case = row["frozen_case"]
        snapshot_path = ROOT / frozen_case["snapshot"]
        snapshot_bytes = snapshot_path.read_bytes()
        snapshot_hash = sha256(snapshot_bytes)
        if snapshot_hash != frozen_case["snapshot_sha256"]:
            raise ValueError(f"frozen snapshot hash mismatch: {row['case_id']}")
        snapshot = json.loads(snapshot_bytes)
        evaluation = evaluate_snapshot(
            row["case_id"], row["window"]["start"], row["window"]["end"], snapshot,
            strategies=("rules",),
        )
        result = evaluation["strategies"]["rules"]
        prediction = result["prediction"]
        gold_roots = row["truth"]["root_causes"]
        old_result = row["strategies"]["rules"]
        cases.append({
            "case_id": row["case_id"],
            "snapshot_sha256": snapshot_hash,
            "expected_root_ids_local_only": gold_roots,
            "prior_exact_root_set": old_result["metrics"]["exact_root_set"],
            "current_root_ids": prediction["root_causes"],
            "current_status": prediction["status"],
            "exact_root_set": set(prediction["root_causes"]) == set(gold_roots),
        })

    prior_exact = sum(case["prior_exact_root_set"] for case in cases)
    current_exact = sum(case["exact_root_set"] for case in cases)
    report = {
        "schema_version": 1,
        "artifact_type": "op3_rules_only_correlation_fix_recheck",
        "status": "completed",
        "created_at_utc": "2026-12-10",
        "synthetic_frozen_snapshots_only": True,
        "source_report_sha256": sha256(source_bytes),
        "implementation_sha256": sha256((ROOT / "opspilot/live_investigation.py").read_bytes()),
        "strategy_eval_sha256": sha256((ROOT / "opspilot/strategy_eval.py").read_bytes()),
        "case_count": len(cases),
        "prior_rules_exact_root_set": {"correct": prior_exact, "total": len(cases)},
        "current_rules_exact_root_set": {"correct": current_exact, "total": len(cases)},
        "model_calls": 0,
        "provider_requests": 0,
        "gold_or_snapshots_sent": False,
        "cases": cases,
        "interpretation": (
            "Rules-only offline re-score after scoping payment counterevidence to the timed-out request trace. "
            "This does not update or replace the prior paid four-strategy model result."
        ),
    }
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


if __name__ == "__main__":
    result = run()
    print(json.dumps({
        "status": result["status"],
        "prior_rules_exact": result["prior_rules_exact_root_set"],
        "current_rules_exact": result["current_rules_exact_root_set"],
        "model_calls": result["model_calls"],
        "report": str(OUTPUT),
    }, ensure_ascii=False))

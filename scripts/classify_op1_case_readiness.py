"""Classify OP-1 catalog cases by real injection readiness without Docker."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "lab/scenarios/op1-case-catalog.json"
TRUTH = ROOT / "lab/scenarios/truth.json"
SCENARIO_SCRIPT = ROOT / "lab/run-scenario.ps1"


def classify(catalog: dict[str, Any], truth: dict[str, Any], scenario_script: str) -> dict[str, Any]:
    match = re.search(r"ValidateSet\(([^)]*)\)", scenario_script)
    if not match:
        raise ValueError("run-scenario.ps1 has no scenario allowlist")
    allowed = set(re.findall(r'"([a-z0-9_]+)"', match.group(1))) - {"none"}
    truth_faults = {case["fault"] for case in truth.get("cases", [])}
    groups: dict[str, list[dict[str, Any]]] = {
        "existing_injector": [], "safe_parameterized": [], "blocked_or_insufficient": [],
    }
    for case in catalog.get("cases", []):
        case_id = case.get("case_id")
        fault = case.get("injection", {}).get("fault")
        if case.get("class") == "insufficient":
            groups["blocked_or_insufficient"].append({
                "case_id": case_id, "fault": fault, "compose_status": case.get("compose_status"),
                "reason": case.get("insufficiency_reason"),
                "required_fixture": case.get("required_fixture"),
                "offline_fixture_ref": case.get("offline_fixture_ref"),
                "compose_evidence_ref": case.get("compose_evidence_ref"),
            })
        elif case_id.startswith("op1-base-") and fault in truth_faults and fault in allowed:
            groups["existing_injector"].append({
                "case_id": case_id, "fault": fault, "compose_status": case.get("compose_status"),
                "adapter": "run-scenario.ps1",
            })
        elif case.get("executor", {}).get("adapter") == "run-op1-case.ps1":
            groups["safe_parameterized"].append({
                "case_id": case_id, "fault": fault, "compose_status": case.get("compose_status"),
                "parameters": case.get("injection", {}).get("parameters", {}),
                "adapter": "run-op1-case.ps1",
                "compose_evidence_ref": case.get("compose_evidence_ref"),
                "attempt_history": case.get("attempt_history", []),
            })
        else:
            groups["blocked_or_insufficient"].append({
                "case_id": case_id, "fault": fault, "compose_status": case.get("compose_status"),
                "reason": case.get("execution_blocker"),
                "required_fixture": case.get("required_fixture"),
            })
    total = sum(map(len, groups.values()))
    if total != len(catalog.get("cases", [])) or total != 26:
        raise ValueError("catalog readiness groups do not cover exactly 26 cases")
    return {
        "schema_version": 1,
        "artifact_type": "op1_case_execution_readiness",
        "status": "passed",
        "scope": "static_mapping_only_no_compose_execution",
        "counts": {name: len(rows) for name, rows in groups.items()},
        "compose_verified_count": sum(
            item.get("compose_status") == "verified"
            for rows in groups.values() for item in rows
        ),
        "groups": groups,
        "model_matrix": "blocked_pending_private_budget_and_fresh_provider_preflight",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    truth = json.loads(TRUTH.read_text(encoding="utf-8"))
    result = classify(catalog, truth, SCENARIO_SCRIPT.read_text(encoding="utf-8-sig"))
    output = args.output if args.output.is_absolute() else ROOT / args.output
    if not output.resolve().is_relative_to(ROOT.resolve()):
        parser.error("output must stay inside repository")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "counts": result["counts"],
        "compose_verified_count": result["compose_verified_count"],
        "model_matrix": result["model_matrix"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

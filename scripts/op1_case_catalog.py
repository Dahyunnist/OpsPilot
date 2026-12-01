"""Validate and summarize an OP-1 synthetic case catalog without running Docker."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


TARGET_COUNTS = {"determinable": 20, "insufficient": 6}
REQUIRED = {
    "case_id", "class", "mechanism", "injection", "expected_evidence",
    "window_seconds", "regression_id", "compose_status",
}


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
    seen_injections: set[tuple[str, str, str]] = set()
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
        if not isinstance(mechanism, str) or not mechanism.strip() or mechanism in seen_mechanisms:
            errors.append(f"{prefix} has empty or duplicate mechanism")
        seen_mechanisms.add(mechanism)
        injection = case["injection"]
        if not isinstance(injection, dict) or not all(
            isinstance(injection.get(key), str) and injection[key].strip()
            for key in ("service", "operation", "fault")
        ):
            errors.append(f"{prefix} injection requires service, operation, and fault")
        else:
            key = (injection["service"], injection["operation"], injection["fault"])
            if key in seen_injections:
                errors.append(f"{prefix} duplicates an injection")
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
        if kind == "insufficient" and not case.get("insufficiency_reason"):
            errors.append(f"{prefix} insufficient case requires insufficiency_reason")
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
        "errors": errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    summary = build_summary(catalog)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if summary["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())

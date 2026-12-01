"""Safely plan or run one explicitly mapped OP-1 catalog case."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import uuid
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "lab/scenarios/op1-case-catalog.json"
ALLOWED_INJECTORS = {"db_pool_exhaustion", "dependency_timeout", "bad_release", "slow_sql", "retry_storm", "double_root"}
LOCAL_IMAGES = (
    "opspilot-lab-gateway:latest", "opspilot-lab-orders:latest", "opspilot-lab-inventory:latest",
    "opspilot-lab-payment:latest", "postgres:16-alpine", "redis:7-alpine",
    "otel/opentelemetry-collector-contrib:0.138.0", "jaegertracing/all-in-one:1.76.0", "prom/prometheus:v3.7.3",
)


def resolve_output(value: str | Path) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = ROOT / path
    resolved = path.resolve()
    if not resolved.is_relative_to(ROOT.resolve()):
        raise ValueError("output path must stay inside repository")
    return resolved


def plan_case(catalog: dict[str, Any], case_id: str, execute: bool = False) -> dict[str, Any]:
    matches = [item for item in catalog.get("cases", []) if item.get("case_id") == case_id]
    if len(matches) != 1:
        raise ValueError("unknown or duplicate case_id")
    case = matches[0]
    entry = {
        "schema_version": 1, "artifact_type": "op1_catalog_case_run", "run_id": str(uuid.uuid4()),
        "case_id": case_id, "mode": "execute" if execute else "dry_run",
        "status": "planned", "injector": None, "request": None, "response": None,
        "evidence_window": None, "cleanup": {"status": "not_started"}, "failure_reason": None,
    }
    fault = case.get("injection", {}).get("fault")
    mapping = case.get("executor")
    if not isinstance(mapping, dict) or mapping.get("injector") not in ALLOWED_INJECTORS or mapping.get("injector") != fault:
        entry.update(status="blocked", failure_reason="no_explicit_supported_injector_mapping")
        return entry
    if case.get("compose_status") != "verified":
        entry.update(status="blocked", failure_reason="case_requires_compose_replay")
        return entry
    entry["injector"] = mapping["injector"]
    if not execute:
        entry["status"] = "planned"
        return entry
    entry.update(status="blocked", failure_reason="execution_adapter_not_implemented")
    return entry


def write_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.replace(path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_id")
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    parser.add_argument("--output", required=True)
    parser.add_argument("--execute", action="store_true", help="execution remains blocked until a replay adapter is implemented")
    args = parser.parse_args(argv)
    try:
        catalog_path = args.catalog.resolve()
        if not catalog_path.is_relative_to(ROOT.resolve()):
            raise ValueError("catalog path must stay inside repository")
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        result = plan_case(catalog, args.case_id, args.execute)
        output = resolve_output(args.output)
        result["recorded_at"] = datetime.now(timezone.utc).isoformat()
        write_atomic(output, result)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"blocked: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"status": result["status"], "case_id": args.case_id, "output": str(output)}, ensure_ascii=False))
    return 0 if result["status"] in {"planned", "passed"} else 2


if __name__ == "__main__":
    raise SystemExit(main())

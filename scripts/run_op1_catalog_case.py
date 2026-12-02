"""Safely plan or run one explicitly mapped OP-1 catalog case."""

from __future__ import annotations

import argparse
import hashlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "lab/scenarios/op1-case-catalog.json"
ALLOWED_INJECTORS = {
    "db_pool_exhaustion", "dependency_timeout", "bad_release", "slow_sql", "retry_storm",
    "double_root", "inventory_latency", "payment_reject", "stale_inventory", "duplicate_delivery",
    "redis_unavailable", "inventory_depleted",
}
LOCAL_IMAGES = (
    "postgres:16-alpine", "redis:7-alpine", "python:3.12-slim",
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
    if case.get("compose_status") != "verified" and not execute:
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


def preflight_local_images(inspect=subprocess.run) -> list[str]:
    missing = []
    for image in LOCAL_IMAGES:
        result = inspect(["docker", "image", "inspect", image], capture_output=True, text=True, check=False)
        if result.returncode != 0:
            missing.append(image)
    return missing


def classify_runner_failure(output: str) -> str:
    lowered = output.lower()
    if "npipe" in lowered or "permission denied" in lowered or "access is denied" in lowered:
        return "docker_access_denied"
    if "already in use" in lowered or "port" in lowered and "use" in lowered:
        return "lab_port_conflict"
    if "evidence requires" in lowered or "evidence lacks" in lowered or "variant lacks" in lowered or "fault did not create" in lowered:
        return "fault_evidence_missing"
    return "compose_runner_failed"


def compose_project_name(fault: str, run_id: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", fault.lower()).strip("-")[:24]
    suffix = re.sub(r"[^a-f0-9]", "", run_id.lower())[:12]
    project = f"opspilot-op1-{slug}-{suffix}"
    if not re.fullmatch(r"opspilot-op1-[a-z0-9-]{8,48}", project):
        raise ValueError("could not construct isolated Compose project name")
    return project


def execute_existing_case(case: dict[str, Any], result: dict[str, Any], output: Path) -> dict[str, Any]:
    fault = case["injection"]["fault"]
    adapter = case.get("executor", {}).get("adapter")
    if adapter == "run-op1-case.ps1" and fault in {"dependency_timeout", "slow_sql", "inventory_latency", "retry_storm", "bad_release", "db_pool_exhaustion", "redis_unavailable", "payment_reject"}:
        scenario = output.with_name(output.stem + ".case.json")
        injection = dict(case["injection"])
        if injection.get("parameters") == {"variant": "baseline"}:
            injection["parameters"] = {}
        write_atomic(scenario, {"schema_version": 1, "case_id": case["case_id"], "injection": injection})
        runner = ROOT / "lab/run-op1-case-clean.ps1"
        run_args = ["-CaseFile", str(scenario)]
    elif fault in {"db_pool_exhaustion", "dependency_timeout", "retry_storm"}:
        scenario = ROOT / "lab/scenarios" / {
            "db_pool_exhaustion": "vertical-db-pool-exhaustion.json",
            "dependency_timeout": "vertical-dependency-timeout.json",
            "retry_storm": "vertical-retry-storm.json",
        }[fault]
        runner = ROOT / "lab/run-op1-case-clean.ps1"
        run_args = ["-CaseFile", str(scenario)]
    else:
        result.update(status="blocked", failure_reason="no_reviewed_isolated_adapter")
        return result
    missing = preflight_local_images()
    if missing:
        result.update(status="blocked", failure_reason="required_local_images_missing")
        result["missing_local_image_count"] = len(missing)
        return result
    run_id = result["run_id"].replace("-", "")
    project = compose_project_name(fault, result["run_id"])
    snapshot = output.with_name(output.stem + ".snapshot.json")
    raw_result = output.with_name(output.stem + ".internal.json")
    env = os.environ.copy()
    env.pop("OPSPILOT_COMPOSE_OVERRIDE", None)
    env["OP1_COMPOSE_PROJECT"] = project
    env["COMPOSE_PROJECT_NAME"] = project
    result["compose_project"] = project
    try:
        completed = subprocess.run([
            "pwsh", "-NoProfile", "-File", str(runner), *run_args,
            "-OutputFile", str(raw_result), "-SnapshotFile", str(snapshot),
        ], cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240, check=False)
        result["cleanup"] = {"status": "requested_by_finally_wrapper", "exit_code": completed.returncode, "volumes_preserved": True}
        result["runner_exit_code"] = completed.returncode
        if raw_result.is_file():
            raw = json.loads(raw_result.read_text(encoding="utf-8-sig"))
            timeline = raw.get("timeline", {})
            result["request"] = {
                "baseline_status": timeline.get("baseline_response_status"),
                "fault_status": timeline.get("fault_response_status"),
                "recovery_status": timeline.get("recovery_response_status"),
            }
            result["response"] = {
                "baseline_ms": timeline.get("baseline_request_duration_ms"),
                "fault_ms": timeline.get("fault_request_duration_ms"),
                "recovery_ms": timeline.get("recovery_request_duration_ms"),
            }
            result["evidence_window"] = timeline.get("assessment_window")
        if snapshot.is_file():
            result["snapshot_sha256"] = hashlib.sha256(snapshot.read_bytes()).hexdigest()
        diagnostic = f"{completed.stdout}\n{completed.stderr}"
        failure_reason = None if completed.returncode == 0 else classify_runner_failure(diagnostic)
        if completed.returncode != 0:
            diagnostic_path = ROOT / ".tmp" / f"op1-runner-{run_id}.log"
            diagnostic_path.parent.mkdir(parents=True, exist_ok=True)
            diagnostic_path.write_text(diagnostic, encoding="utf-8")
            result["local_diagnostic_saved"] = True
        result.update(status="passed" if completed.returncode == 0 else "failed", failure_reason=failure_reason)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        result.update(status="failed", failure_reason="compose_runner_error")
        result["cleanup"] = {"status": "unknown", "volumes_preserved": True}
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_id")
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    parser.add_argument("--output", required=True)
    parser.add_argument("--execute", action="store_true", help="execute only a case with an explicit reviewed adapter")
    args = parser.parse_args(argv)
    try:
        catalog_path = args.catalog.resolve()
        if not catalog_path.is_relative_to(ROOT.resolve()):
            raise ValueError("catalog path must stay inside repository")
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
        output = resolve_output(args.output)
        matches = [item for item in catalog.get("cases", []) if item.get("case_id") == args.case_id]
        if len(matches) != 1:
            raise ValueError("unknown or duplicate case_id")
        result = plan_case(catalog, args.case_id, args.execute)
        if args.execute and result["status"] in {"planned", "blocked"} and (
            result["failure_reason"] == "execution_adapter_not_implemented" or
            (result["failure_reason"] is None and result["injector"] is not None)
        ):
            result = execute_existing_case(matches[0], result, output)
        result["recorded_at"] = datetime.now(timezone.utc).isoformat()
        write_atomic(output, result)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"blocked: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"status": result["status"], "case_id": args.case_id, "output": str(output)}, ensure_ascii=False))
    return 0 if result["status"] in {"planned", "passed"} else 2


if __name__ == "__main__":
    raise SystemExit(main())

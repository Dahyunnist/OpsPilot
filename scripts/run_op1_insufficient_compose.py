"""Replay six synthetic evidence gaps through one isolated Compose source."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from typing import Any
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.op1_case_catalog import validate_catalog  # noqa: E402
from scripts.op1_source_fault_harness import CATALOG_CASE_IDS, FAULTS, run_source_fault  # noqa: E402

CATALOG = ROOT / "lab/scenarios/op1-case-catalog.json"
COMPOSE = ROOT / "lab/source-fault-compose.yaml"
COMPOSE_SERVICE = "telemetry-fault-source"
IMAGE = "python:3.12-slim"
EXPECTED_SOURCE = {
    "logs_unavailable": ("logs", "error"),
    "trace_export_delay": ("traces", "recovered"),
    "metrics_unavailable": ("metrics", "error"),
    "deployment_gap": ("deployments", "empty"),
    "logs_truncated": ("logs", "truncated"),
    "orphan_trace": ("traces", "orphaned"),
}
EXPECTED_INVESTIGATOR_SOURCE_STATUS = {
    "logs_unavailable": "error",
    "trace_export_delay": "ok",
    "metrics_unavailable": "error",
    "deployment_gap": "empty",
    "logs_truncated": "ok",
    "orphan_trace": "ok",
}
DEFAULT_OUTPUT = ROOT / "reports" / "op2-insufficient-compose-matrix.json"


def compose_base(project: str) -> list[str]:
    if not re.fullmatch(r"op2-insuff-[0-9a-f]{12}", project):
        raise ValueError("Compose project must be a generated OP-2 isolation ID")
    return ["docker", "compose", "-p", project, "-f", str(COMPOSE)]


def compose_down_command(project: str) -> list[str]:
    return [*compose_base(project), "down", "--remove-orphans", "--timeout", "10"]


def _checked(args: list[str], *, env: dict[str, str] | None = None) -> str:
    completed = subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120)
    if completed.returncode:
        detail = (completed.stderr or completed.stdout).strip()[-1200:]
        detail = re.sub(re.escape(str(ROOT)), "<repo>", detail, flags=re.IGNORECASE)
        detail = re.sub(r"(?i)[A-Z]:\\Users\\[^\\\s]+", "<user-path>", detail)
        detail = re.sub(r"(?i)(?:api[_-]?key|token|secret)\s*[:=]\s*[^\s]+", "<redacted>", detail)
        raise RuntimeError(f"exit={completed.returncode}; {detail or 'no command detail'}")
    return completed.stdout.strip()


def _container_identity() -> set[tuple[str, str]]:
    output = _checked(["docker", "ps", "--all", "--format", "{{json .}}"])
    rows = [json.loads(line) for line in output.splitlines() if line.strip()]
    return {(str(row.get("ID", "")), str(row.get("Names", ""))) for row in rows}


def _volume_names() -> set[str]:
    return set(_checked(["docker", "volume", "ls", "--quiet"]).splitlines())


def project_resource_command(kind: str, project: str) -> list[str]:
    label = f"label=com.docker.compose.project={project}"
    if kind == "ps":
        return ["docker", "ps", "--all", "--quiet", "--filter", label]
    if kind == "network":
        return ["docker", "network", "ls", "--quiet", "--filter", label]
    raise ValueError("unsupported Compose resource kind")


def _project_resource_count(kind: str, project: str) -> int:
    output = _checked(project_resource_command(kind, project))
    return len([line for line in output.splitlines() if line.strip()])


def _write_report(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent,
            prefix=path.name + ".", suffix=".tmp", delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    temporary.replace(path)


def _catalog_cases() -> list[dict[str, Any]]:
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    if validate_catalog(catalog):
        raise ValueError("case catalog failed validation")
    rows = [case for case in catalog["cases"] if case.get("class") == "insufficient"]
    found = {case.get("injection", {}).get("fault") for case in rows}
    if len(rows) != 6 or found != FAULTS:
        raise ValueError("catalog does not contain the six registered source-fault cases")
    if {case["injection"]["fault"]: case["case_id"] for case in rows} != CATALOG_CASE_IDS:
        raise ValueError("catalog case identifiers differ from the reviewed fault mapping")
    return rows


def _verify_outcome(fault: str, outcome: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
    source, expected = EXPECTED_SOURCE[fault]
    investigation = outcome.get("investigation", {})
    statuses = investigation.get("source_status", {})
    evidence = outcome.get("evidence", {})
    if fault == "trace_export_delay":
        source_verified = evidence.get("initial_record_count") == 0 and evidence.get("recovered") is True
    elif fault == "logs_truncated":
        source_verified = (outcome.get("source_status") == expected and evidence.get("truncated") is True
            and evidence.get("limit") == 1)
    elif fault == "orphan_trace":
        source_verified = (outcome.get("source_status") == expected and evidence.get("order_correlation") is False
            and evidence.get("decision") == "abstain")
    else:
        source_verified = outcome.get("source_status") == expected
    source_verified = source_verified and statuses.get(source) == EXPECTED_INVESTIGATOR_SOURCE_STATUS[fault]
    window_verified = outcome.get("window_seconds") == 30
    abstained = (investigation.get("decision") == "abstain"
        and investigation.get("root_cause_count") == 0)
    observation = {
        "target_source": source,
        "target_source_status": outcome.get("source_status"),
        "investigator_source_status": statuses.get(source),
        "expected_source_condition": expected,
        "decision": investigation.get("decision"),
        "window_seconds": outcome.get("window_seconds"),
        "root_cause_count": investigation.get("root_cause_count"),
        "evidence_reference_count": investigation.get("evidence_reference_count"),
        "evidence_summary": evidence,
    }
    return source_verified and abstained and window_verified, observation


def run_matrix(output: Path) -> dict[str, Any]:
    project = f"op2-insuff-{uuid.uuid4().hex[:12]}"
    base = compose_base(project)
    catalog_rows = _catalog_cases()
    if output.exists():
        raise FileExistsError(f"refusing to overwrite prior report: {output.name}")
    baseline_containers = _container_identity()
    baseline_volumes = _volume_names()
    started = False
    report: dict[str, Any] = {
        "schema_version": 1,
        "artifact_type": "op2_insufficient_compose_matrix",
        "run_id": str(uuid.uuid4()),
        "status": "running",
        "scope": "synthetic_compose_only_no_model_calls_no_external_telemetry",
        "compose_project": project,
        "catalog_case_count": len(catalog_rows),
        "model_calls": 0,
        "cases": [],
        "cleanup": {"attempted": False, "project_containers_removed": False,
            "project_networks_removed": False, "volumes_preserved": False,
            "preexisting_containers_unchanged": False},
    }
    _write_report(output, report)
    failure_stage = "docker_preflight"
    try:
        _checked(["docker", "info", "--format", "{{.ServerVersion}}"])
        _checked(["docker", "image", "inspect", IMAGE, "--format", "{{.Id}}"])
        if _project_resource_count("ps", project) or _project_resource_count("network", project):
            raise ValueError("generated Compose project already owns resources")
        env = os.environ.copy()
        env["LAB_SOURCE_FAULT"] = "logs_unavailable"
        failure_stage = "compose_config"
        _checked([*base, "config", "--quiet"], env=env)
        report["preflight"] = {"docker_available": True, "local_image_available": True,
            "pull_performed": False, "fixed_host_ports_used": False,
            "project_collision": False, "existing_container_count": len(baseline_containers)}

        for case in catalog_rows:
            fault = case["injection"]["fault"]
            case_run_id = str(uuid.uuid4())
            stage = "compose_up"
            row: dict[str, Any] = {"case_id": case["case_id"], "fault": fault,
                "run_id": case_run_id, "status": "failed", "compose_status": "failed"}
            env = os.environ.copy()
            env["LAB_SOURCE_FAULT"] = fault
            try:
                if _project_resource_count("ps", project) == 0:
                    stage = "compose_up"
                started = True
                _checked([*base, "up", "--detach", "--force-recreate", "--pull", "never", COMPOSE_SERVICE], env=env)
                owned = _project_resource_count("ps", project)
                if owned != 1:
                    raise RuntimeError("Compose isolation check expected exactly one project container")
                stage = "port_discovery"
                published = _checked([*base, "port", COMPOSE_SERVICE, "8080"])
                match = re.search(r"127\.0\.0\.1:(\d+)", published)
                if not match:
                    raise RuntimeError("Compose did not publish the source on loopback")
                endpoint = f"http://127.0.0.1:{match.group(1)}"
                opener = build_opener(ProxyHandler({}))
                deadline = time.monotonic() + 15
                while True:
                    try:
                        with opener.open(endpoint + "/healthz", timeout=1) as response:
                            health = json.loads(response.read())
                        if health.get("healthy") is True and health.get("fault") == fault:
                            break
                    except (OSError, ValueError, URLError):
                        if time.monotonic() >= deadline:
                            raise RuntimeError("synthetic source health check timed out")
                        time.sleep(0.2)
                stage = "telemetry_and_investigation"
                outcome = run_source_fault(fault, endpoint=endpoint)
                passed, observation = _verify_outcome(fault, outcome)
                row.update(observation)
                row["status"] = "passed" if passed and outcome["status"] == "passed" else "failed"
                row["compose_status"] = row["status"]
                if row["status"] != "passed":
                    row["failure_stage"] = stage
                    row["failure_type"] = "evidence_or_abstention_contract_mismatch"
            except Exception as exc:
                row["failure_stage"] = stage
                row["failure_type"] = type(exc).__name__
                row["failure_detail"] = str(exc)[:1200]
            report["cases"].append(row)
            _write_report(output, report)

    except Exception as exc:
        report["preflight"] = {"passed": False, "failure_stage": failure_stage,
            "failure_type": type(exc).__name__, "failure_detail": str(exc)[:1200], "pull_performed": False}
    finally:
        report["cleanup"]["attempted"] = started
        if started:
            try:
                cleanup_env = os.environ.copy()
                cleanup_env["LAB_SOURCE_FAULT"] = "logs_unavailable"
                _checked(compose_down_command(project), env=cleanup_env)
            except Exception as exc:
                report["cleanup"]["failure_type"] = type(exc).__name__
                report["cleanup"]["failure_detail"] = str(exc)[:1200]
        try:
            report["cleanup"]["project_containers_removed"] = _project_resource_count("ps", project) == 0
            report["cleanup"]["project_networks_removed"] = _project_resource_count("network", project) == 0
            report["cleanup"]["volumes_preserved"] = _volume_names() == baseline_volumes
            report["cleanup"]["preexisting_containers_unchanged"] = _container_identity() == baseline_containers
        except Exception as exc:
            report["cleanup"]["failure_type"] = type(exc).__name__

    cases_passed = len(report["cases"]) == 6 and all(case["status"] == "passed" for case in report["cases"])
    cleanup_passed = all(report["cleanup"].get(key) is True for key in (
        "project_containers_removed", "project_networks_removed", "volumes_preserved",
        "preexisting_containers_unchanged"))
    preflight_passed = report.get("preflight", {}).get("docker_available") is True
    report["status"] = "passed" if cases_passed and cleanup_passed and preflight_passed else "failed"
    report["coverage"] = {"case_count": len(report["cases"]),
        "passed_count": sum(case["status"] == "passed" for case in report["cases"]),
        "pending_count": 6 - len(report["cases"]),
        "model_matrix_snapshots_created": 0,
        "compose_cases_verified": cases_passed}
    _write_report(output, report)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    output = args.output if args.output.is_absolute() else ROOT / args.output
    output = output.resolve()
    if not output.is_relative_to(ROOT) or output.name in {"", ".", ".."}:
        parser.error("output must stay inside repository")
    try:
        report = run_matrix(output)
    except Exception as exc:
        print(json.dumps({"status": "failed", "failure_type": type(exc).__name__}, ensure_ascii=False))
        return 1
    print(json.dumps({"status": report["status"], "cases": report["coverage"]["case_count"],
        "passed": report["coverage"]["passed_count"], "pending": report["coverage"]["pending_count"],
        "cleanup": report["cleanup"]}, ensure_ascii=False))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())

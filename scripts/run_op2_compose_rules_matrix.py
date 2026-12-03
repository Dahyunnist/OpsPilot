"""Run isolated synthetic Compose cases sequentially, then score rules only."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.run_op1_catalog_case import compose_project_name

CATALOG = ROOT / "lab/scenarios/op1-case-catalog.json"


def select_cases(catalog: dict[str, Any], *, run_all: bool, limit: int) -> list[dict[str, Any]]:
    cases = [case for case in catalog.get("cases", []) if case.get("class") == "determinable"]
    if len(cases) != 20 or len({case.get("case_id") for case in cases}) != 20:
        raise ValueError("catalog must contain 20 unique determinable cases")
    if run_all:
        return cases
    if not 1 <= limit <= 20:
        raise ValueError("limit must be from 1 through 20")
    return cases[:limit]


def load_resume_results(resume_dir: Path, catalog_sha256: str, allowed_case_ids: set[str]) -> dict[str, Any]:
    resume_dir = resume_dir.resolve()
    if not resume_dir.is_relative_to(ROOT.resolve()):
        raise ValueError("resume directory must stay inside repository")
    execution_path = resume_dir / "execution.json"
    execution = json.loads(execution_path.read_text(encoding="utf-8"))
    if (execution.get("artifact_type") != "op2_synthetic_compose_rules_matrix_execution" or
        execution.get("source_catalog_sha256") != catalog_sha256 or
        execution.get("evaluation_exit_code") != 0):
        raise ValueError("resume run is incomplete or uses a different frozen catalog")
    run_id = execution.get("matrix_run_id")
    project = execution.get("compose_project")
    if not isinstance(run_id, str) or project != compose_project_name("matrix", run_id):
        raise ValueError("resume matrix project is not bound to its run ID")
    if execution.get("project_volume_count") != 2:
        raise ValueError("resume matrix must retain exactly its two project volumes")
    evaluation_path = (ROOT / execution["evaluation_report"]).resolve()
    if not evaluation_path.is_relative_to(ROOT.resolve()):
        raise ValueError("resume evaluation path escapes repository")
    evaluated = json.loads(evaluation_path.read_text(encoding="utf-8"))
    if (evaluated.get("status") != "completed" or evaluated.get("model_calls") != 0 or
        evaluated.get("matrix_run_id") != run_id):
        raise ValueError("resume rules evaluation is incomplete")
    reused = []
    seen = set()
    for row in execution.get("execution", []):
        case_id = row.get("case_id")
        if case_id not in allowed_case_ids or case_id in seen or row.get("exit_code") != 0:
            raise ValueError("resume execution contains failed, duplicate, or unknown cases")
        result_path = (ROOT / row["result"]).resolve()
        if not result_path.is_relative_to(ROOT.resolve()) or not result_path.is_file():
            raise ValueError("resume run result is missing or escapes repository")
        reused.append((case_id, result_path))
        seen.add(case_id)
    if not reused:
        raise ValueError("resume execution contains no successful cases")
    if {row.get("case_id") for row in evaluated.get("cases", [])} != seen or len(evaluated.get("cases", [])) != len(seen):
        raise ValueError("resume evaluation does not match executed cases")
    return {"matrix_run_id": run_id, "compose_project": project, "runs": reused}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=CATALOG)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=3, help="run first N cases; default 3 for pipeline validation")
    parser.add_argument("--all", action="store_true", help="run all 20 determinable cases")
    parser.add_argument("--resume-from", type=Path, help="reuse successful case snapshots from a prior stage")
    args = parser.parse_args(argv)
    catalog_path = args.catalog.resolve()
    output_dir = args.output_dir if args.output_dir.is_absolute() else ROOT / args.output_dir
    output_dir = output_dir.resolve()
    if not catalog_path.is_relative_to(ROOT.resolve()) or not output_dir.is_relative_to(ROOT.resolve()):
        parser.error("catalog and output directory must stay inside repository")
    if output_dir.exists():
        parser.error("output directory already exists; use a fresh run directory")
    raw_catalog = catalog_path.read_bytes()
    catalog = json.loads(raw_catalog.decode("utf-8"))
    try:
        cases = select_cases(catalog, run_all=args.all, limit=args.limit)
    except ValueError as exc:
        parser.error(str(exc))

    run_id = str(uuid.uuid4())
    project = compose_project_name("matrix", run_id)
    runs_dir = output_dir / "runs"
    runs_dir.mkdir(parents=True)
    run_results = []
    execution = []
    case_ids = {case["case_id"] for case in cases}
    if args.resume_from:
        if not args.all:
            parser.error("--resume-from requires --all")
        try:
            resume = load_resume_results(args.resume_from, hashlib.sha256(raw_catalog).hexdigest(), case_ids)
            run_id = resume["matrix_run_id"]
            project = resume["compose_project"]
            for case_id, result_path in resume["runs"]:
                run_results.append(result_path)
                execution.append({"case_id": case_id, "exit_code": 0,
                    "result": result_path.relative_to(ROOT.resolve()).as_posix(), "reused": True})
        except (OSError, ValueError, json.JSONDecodeError, KeyError) as exc:
            parser.error(f"cannot reuse prior stage: {type(exc).__name__}")
    reused_ids = {row["case_id"] for row in execution}
    first_fresh_case = not execution
    for case in cases:
        if case["case_id"] in reused_ids:
            continue
        result_path = runs_dir / f"{case['case_id']}.json"
        relative_result = result_path.relative_to(ROOT.resolve()).as_posix()
        child_env = os.environ.copy()
        child_env["OPSPILOT_MATRIX_RUN_ID"] = run_id
        child_env["OPSPILOT_COMPOSE_PROJECT"] = project
        child_env["OPSPILOT_MATRIX_FRESH"] = "1" if first_fresh_case else "0"
        completed = subprocess.run([
            sys.executable, str(ROOT / "scripts/run_op1_catalog_case.py"), case["case_id"],
            "--execute", "--output", relative_result,
        ], cwd=ROOT, env=child_env, check=False)
        run_results.append(result_path)
        execution.append({"case_id": case["case_id"], "exit_code": completed.returncode,
            "result": relative_result, "reused": False})
        first_fresh_case = False
        if completed.returncode != 0:
            break

    report_path = output_dir / "matrix.json"
    evaluator_args = [sys.executable, str(ROOT / "scripts/evaluate_op2_compose_rules.py"),
        "--catalog", str(catalog_path), "--output", str(report_path), "--matrix-run-id", run_id]
    for run_result in run_results:
        evaluator_args.extend(("--run-result", str(run_result)))
    evaluated = subprocess.run(evaluator_args, cwd=ROOT, check=False)
    volume_counts = []
    for result_path in run_results:
        try:
            run_result = json.loads(result_path.read_text(encoding="utf-8"))
            cleanup = run_result.get("cleanup", {})
            volume_counts.append(cleanup.get("project_volumes_after"))
        except (OSError, json.JSONDecodeError):
            volume_counts.append(None)
    project_volume_count = volume_counts[-1] if volume_counts else None
    report = {
        "schema_version": 1, "artifact_type": "op2_synthetic_compose_rules_matrix_execution",
        "matrix_run_id": run_id, "source_catalog_sha256": hashlib.sha256(raw_catalog).hexdigest(),
        "compose_project": project, "volume_policy": "reuse_and_retain_project_volumes",
        "project_volume_count": project_volume_count,
        "project_volume_count_max": max((value for value in volume_counts if isinstance(value, int)), default=None),
        "scope": "synthetic_only", "selected_case_count": len(cases),
        "executed_case_count": sum(not row.get("reused", False) for row in execution),
        "reused_case_count": sum(row.get("reused", False) for row in execution),
        "execution": execution, "evaluation_report": report_path.relative_to(ROOT.resolve()).as_posix(),
        "evaluation_exit_code": evaluated.returncode,
    }
    summary_path = output_dir / "execution.json"
    summary_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"matrix_run_id": run_id, "selected": len(cases),
        "executed": len(execution), "evaluation_exit_code": evaluated.returncode,
        "execution_report": summary_path.relative_to(ROOT.resolve()).as_posix()}, ensure_ascii=False))
    return 0 if evaluated.returncode == 0 and len(execution) == len(cases) else 2


if __name__ == "__main__":
    raise SystemExit(main())

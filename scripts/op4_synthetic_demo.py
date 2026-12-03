"""Run an isolated, synthetic OP-4 approval and rollback dry-run demo."""
from __future__ import annotations

import argparse
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import re
import sys
import uuid

from opspilot import action_cli


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASE_ID = "op4-demo-retest-01"
CASE_ID_PATTERN = re.compile(r"op4-demo-[A-Za-z0-9][A-Za-z0-9_-]{0,48}\Z")


def build_report(case_id: str | None = None) -> dict:
    run_id = f"op4-demo-run-{uuid.uuid4()}"
    case_id = case_id or f"op4-demo-{uuid.uuid4().hex}"
    if not CASE_ID_PATTERN.fullmatch(case_id):
        raise ValueError("case ID must use the op4-demo- prefix and safe characters")
    record_id = f"synthetic-log-{uuid.uuid4().hex}"
    ref = {"source": "logs", "record_id": record_id}
    return {"incident_id": case_id, "run_id": run_id, "synthetic_only": True,
        "evidence_refs": [ref], "query_trace": [{"source": "logs", "status": "ok",
            "params": {"limit": 1}, "records": [{"record_id": record_id}]}],
        "recommendation": {"action_id": "rollback_order_config", "action": "rollback_release",
            "target": "orders", "environment": "test", "risk": "high", "requires_approval": True}}


def validate_result(report: dict, result: dict, event: dict) -> None:
    if not report.get("synthetic_only") or not report.get("run_id") or not report.get("evidence_refs"):
        raise ValueError("synthetic investigation binding invalid")
    expected = {"status": "simulated_execution", "action": "rollback_release", "target": "orders",
        "environment": "test", "external_system_calls": 0, "external_writes": 0}
    if any(result.get(key) != value for key, value in expected.items()):
        raise ValueError("dry-run result did not meet simulation contract")
    verification = result.get("rollback_verification", {})
    if verification.get("status") != "simulated_pass" or verification.get("real_environment_verified") is not False:
        raise ValueError("rollback verification claims are invalid")
    if event.get("event_type") != "dry_run_completed" or event.get("status") != "simulated_execution":
        raise ValueError("audit event is not completed simulation")
    if event.get("case_id") != report["incident_id"] or event.get("external_system_calls") != 0 or event.get("external_writes") != 0:
        raise ValueError("audit event binding or external-call count invalid")


def run_demo(output_root: Path, case_id: str | None = None) -> dict:
    output_root = output_root.resolve()
    allowed_root = (ROOT / ".tmp").resolve()
    if output_root != allowed_root and allowed_root not in output_root.parents:
        raise ValueError("demo output must stay inside repository .tmp")
    report = build_report(case_id)
    run_dir = output_root / f"op4-demo-{uuid.uuid4().hex}"
    state_dir = run_dir / "state"
    approval_dir = state_dir / "approvals"
    report_path = run_dir / "investigation.json"
    key_path = state_dir / "approval.key"
    audit_path = state_dir / "audit.jsonl"
    run_dir.mkdir(parents=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    original_paths = action_cli.KEY_PATH, action_cli.APPROVAL_DIR, action_cli.AUDIT_PATH
    action_cli.KEY_PATH, action_cli.APPROVAL_DIR, action_cli.AUDIT_PATH = key_path, approval_dir, audit_path
    try:
        approve_args = ["approve", "--case-id", report["incident_id"], "--action", "rollback_release",
            "--target", "orders", "--environment", "test", "--actor-id", "local-release-manager",
            "--identity-mode", "local-test", "--investigation-report", str(report_path)]
        if action_cli.main(approve_args) != 0:
            raise RuntimeError("approval rejected; no dry-run performed")
        tickets = list(approval_dir.glob("*.json"))
        if len(tickets) != 1:
            raise RuntimeError("expected one isolated approval ticket")
        stdout = io.StringIO()
        stderr = io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = action_cli.main(["dry-run", "--approval-file", str(tickets[0]),
                "--investigation-report", str(report_path), "--environment", "test", "--dry-run",
                "--actor-id", "local-release-manager", "--identity-mode", "local-test"])
        if code != 0:
            raise RuntimeError("isolated dry-run rejected")
        result = json.loads(stdout.getvalue())
        events = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
        event = next((item for item in reversed(events) if item.get("event_type") == "dry_run_completed"), None)
        if event is None:
            raise RuntimeError("isolated dry_run_completed event missing")
        validate_result(report, result, event)
        return {"status": "verified_simulated_only", "case_id": report["incident_id"],
            "run_id": report["run_id"], "external_calls": 0, "external_writes": 0,
            "real_environment_verified": False, "artifacts_directory": str(run_dir)}
    finally:
        action_cli.KEY_PATH, action_cli.APPROVAL_DIR, action_cli.AUDIT_PATH = original_paths


def main() -> int:
    parser = argparse.ArgumentParser(description="Run isolated synthetic OP-4 approval dry-run")
    parser.add_argument("--output-root", type=Path, default=ROOT / ".tmp")
    parser.add_argument("--case-id", default=DEFAULT_CASE_ID,
        help="stable synthetic case ID; the operator must still enter the complete approval text")
    args = parser.parse_args()
    try:
        if not CASE_ID_PATTERN.fullmatch(args.case_id):
            raise ValueError("case ID must use the op4-demo- prefix and safe characters")
        print(f"请在确认提示处完整输入：APPROVE {args.case_id}（不能只输入 APPROVE）", file=sys.stderr)
        print(json.dumps(run_demo(args.output_root, args.case_id), ensure_ascii=False))
        return 0
    except (RuntimeError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc), "external_calls": 0}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

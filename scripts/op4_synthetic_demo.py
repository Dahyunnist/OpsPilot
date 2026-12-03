"""Create and validate synthetic OP-4 rollback dry-run demo artifacts."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import uuid


def build_report() -> dict:
    run_id = f"op4-demo-run-{uuid.uuid4()}"
    case_id = f"op4-demo-{uuid.uuid4().hex}"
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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(build_report(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": "synthetic_report_created", "model_calls": 0}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

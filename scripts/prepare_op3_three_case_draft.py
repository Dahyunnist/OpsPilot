"""Create a non-executable, redacted OP-3 three-case run plan for review."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.evaluate_op2_frozen import (CAP_USD, FIXED_WORST_CASE_USD, FROZEN_LIVE_CASES,
    STRATEGIES, _load_frozen_cases, _planned_requests)


SOURCE_PLAN = ROOT / "reports" / "op3-three-case-user-authorization-2026-12-07.json"
MISSING_PREFLIGHT_SOURCE = "reports/op3-multiagent-final-6b03e236-6a28-4f40-b752-a6325f522cb3.json"
MAX_COMPLETION_TOKENS = 512


def _validate_source_budget(source: dict[str, object]) -> None:
    if not isinstance(source, dict):
        raise ValueError("source authorization budget is unavailable")
    authorization = source.get("authorization", {})
    budget = source.get("budget", {})
    if not isinstance(authorization, dict) or not isinstance(budget, dict):
        raise ValueError("source authorization budget is unavailable")
    try:
        reserve = Decimal(str(authorization.get("reserve_usd")))
        cap = Decimal(str(budget.get("project_cap_usd")))
        expected_reserve = Decimal(str(FIXED_WORST_CASE_USD))
        expected_cap = Decimal(str(CAP_USD))
    except InvalidOperation as exc:
        raise ValueError("source authorization budget is invalid") from exc
    if (not reserve.is_finite() or reserve <= 0 or reserve != expected_reserve
            or not cap.is_finite() or cap != expected_cap or reserve > cap):
        raise ValueError("source authorization budget differs from the current run plan")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_draft(run_id: str | None = None) -> dict[str, object]:
    source = json.loads(SOURCE_PLAN.read_text(encoding="utf-8"))
    _validate_source_budget(source)
    frozen, cases = _load_frozen_cases(set(FROZEN_LIVE_CASES))
    case_ids = [case["spec"]["id"] for case in cases]
    snapshot_hashes = {case["spec"]["id"]: case["snapshot_sha256"] for case in cases}
    old_scope = source.get("scope", {})
    if (old_scope.get("case_ids") != case_ids
            or old_scope.get("snapshot_sha256") != snapshot_hashes
            or old_scope.get("strategies") != list(STRATEGIES)):
        raise ValueError("existing authorization scope differs from current frozen cases")
    request_plan = _planned_requests(cases, STRATEGIES)
    old_max_requests = source.get("authorization", {}).get("max_provider_requests")
    if request_plan.get("max_provider_requests") != old_max_requests:
        raise ValueError("request ceiling differs from the reviewed authorization")

    run_id = run_id or str(uuid.uuid4())
    try:
        uuid.UUID(run_id)
    except (ValueError, AttributeError) as exc:
        raise ValueError("run ID must be a UUID") from exc
    preflight_claim = {
        "run_id": run_id,
        "source": "user-provided host preflight summary",
        "status": "reported_passed_unverified",
        "balance_available": True,
        "cny_available": True,
        "model_list_ok": True,
        "freshness_reported": True,
        "snapshot_hashes_reported_verified": True,
        "case_count_reported": 3,
        "inference_calls": 0,
        "observed_at": None,
        "source_artifact_sha256": None,
        "execution_grade": False,
    }
    return {
        "schema_version": 1,
        "artifact_type": "op3_three_case_paid_run_draft",
        "status": "blocked_pending_preflight_artifact_and_user_sha_confirmation",
        "executable": False,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "run_id": run_id,
        "source_authorization_plan": {
            "path": SOURCE_PLAN.relative_to(ROOT).as_posix(),
            "sha256": _sha256(SOURCE_PLAN),
            "scope_reused": True,
        },
        "scope": {
            "dataset_spec_sha256": frozen["spec_sha256"],
            "case_ids": case_ids,
            "snapshot_sha256": snapshot_hashes,
            "strategies": list(STRATEGIES),
            "max_completion_tokens": MAX_COMPLETION_TOKENS,
            "max_provider_requests": request_plan["max_provider_requests"],
            "per_case_request_ceiling": [
                {"case_id": item["case_id"], "max_provider_requests": item["max_provider_requests"]}
                for item in request_plan["per_case"]
            ],
        },
        "budget": {
            "reserve_ceiling_usd": FIXED_WORST_CASE_USD,
            "project_cap_usd": CAP_USD,
            "cap_gate_last_checked": "passed_before_host_preflight",
            "account_balance": "not_recorded",
            "cumulative_spend": "not_recorded",
        },
        "provider_preflight_attestation": preflight_claim,
        "deduplication": {
            "reuse_valid_checkpoints": True,
            "never_resend_ledger_settled_unapproved_payloads": True,
            "retries_enabled": False,
            "prior_paid_payload_scope": "existing_plan_allowlist_only",
        },
        "execution_gate": {
            "passed": False,
            "blockers": [
                "host preflight summary has no machine-readable timestamped artifact or SHA-256",
                f"existing plan evidence source is missing: {MISSING_PREFLIGHT_SOURCE}",
                "user must review and confirm this new plan SHA before any inference request",
            ],
        },
    }


def write_draft(output_dir: Path, run_id: str | None = None) -> tuple[Path, str, dict[str, object]]:
    plan = build_draft(run_id)
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"op3-three-case-pending-plan-{plan['run_id']}.json"
    if path.exists():
        raise FileExistsError("refusing to overwrite an existing pending plan")
    path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path, _sha256(path), plan


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "reports")
    parser.add_argument("--run-id")
    args = parser.parse_args()
    try:
        path, digest, plan = write_draft(args.output_dir, args.run_id)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "blocked", "reason_type": type(exc).__name__}), file=sys.stderr)
        return 2
    print(json.dumps({"status": plan["status"], "plan_path": path.as_posix(),
        "plan_sha256": digest, "run_id": plan["run_id"], "executable": False}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Create a non-executable, hash-bound OP-3 payload plan for user review."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.evaluate_op2_frozen import (  # noqa: E402
    CAP_USD, FIXED_WORST_CASE_USD, FROZEN_LIVE_CASES, STRATEGIES,
    _load_frozen_cases, _planned_requests,
)
from scripts.prepare_op3_three_case_draft import (  # noqa: E402
    SOURCE_PLAN, _validate_source_budget,
)
from scripts.prepare_op3_payload_review import prepare_payload_review  # noqa: E402

OLD_REVIEW = ROOT / "reports" / "op3-multiagent-payload-review-2026-11-15.json"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build_plan(run_id: str | None = None) -> dict[str, object]:
    source = json.loads(SOURCE_PLAN.read_text(encoding="utf-8"))
    _validate_source_budget(source)
    run_id = run_id or str(uuid.uuid4())
    uuid.UUID(run_id)
    frozen, cases = _load_frozen_cases(set(FROZEN_LIVE_CASES))
    review = prepare_payload_review()
    if (review["validation"]["provider_requests"] != 0
            or review["validation"]["gold_in_payload"] is not False
            or review["validation"]["credentials_in_payload"] is not False
            or review["validation"]["real_customer_data_in_payload"] is not False):
        raise ValueError("offline payload review did not satisfy data boundary")
    static = review["static_request_hashes"]
    if len(static) != 15 or review["request_plan_max_provider_requests"] != 18:
        raise ValueError("current request inventory differs from approved scope")
    old = json.loads(OLD_REVIEW.read_text(encoding="utf-8"))
    old_hashes = {item["request_body_sha256"] for item in old["static_request_hashes"]}
    matching = sum(item["request_body_sha256"] in old_hashes for item in static)
    expected_ids = [case["spec"]["id"] for case in cases]
    snapshots = {case["spec"]["id"]: case["snapshot_sha256"] for case in cases}
    requests = _planned_requests(cases, STRATEGIES)
    if requests["max_provider_requests"] != 18:
        raise ValueError("request ceiling differs from approved scope")
    hashes = [{key: item[key] for key in (
        "case_id", "kind", "source", "system_sha256", "user_payload_sha256",
        "request_body_sha256", "token_budget", "max_tokens")}
        for item in static]
    dynamic = [{key: item[key] for key in (
        "case_id", "kind", "system_sha256", "token_budget", "max_tokens")}
        for item in review["dynamic_adjudicator_templates"]]
    return {
        "schema_version": 1,
        "artifact_type": "op3_three_case_payload_plan_pending_review",
        "status": "blocked_pending_fresh_host_preflight_and_user_confirmation",
        "executable": False,
        "run_id": run_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_user_authorization_plan_sha256": sha256_file(SOURCE_PLAN),
        "scope": {
            "dataset_spec_sha256": frozen["spec_sha256"],
            "case_ids": expected_ids,
            "snapshot_sha256": snapshots,
            "strategies": list(STRATEGIES),
            "max_provider_requests": 18,
            "max_completion_tokens": 1024,
            "reserve_ceiling_usd": float(FIXED_WORST_CASE_USD),
            "project_cap_usd": CAP_USD,
        },
        "payload_review": {
            "static_hash_count": len(hashes),
            "old_review_static_hash_matches": matching,
            "static_requests": hashes,
            "dynamic_adjudicator_count": len(dynamic),
            "dynamic_templates": dynamic,
            "dynamic_hash_policy": "hash sanitized expert outputs immediately before each request; response-dependent user payload cannot be frozen earlier",
            "review_artifact_sha256": hashlib.sha256(json.dumps(
                review, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")).hexdigest(),
        },
        "preflight": {
            "required": True,
            "run_id": run_id,
            "plan_sha256": "host wrapper binds exact file hash",
            "inference_calls": 0,
            "evidence": "fresh host balance, model-list, snapshot and reserve check",
        },
        "execution_gate": {
            "passed": False,
            "blockers": ["fresh host preflight evidence not yet bound", "user confirmation of this plan SHA required"],
        },
        "validation": {"provider_requests": 0, "gold_in_payload": False,
            "credentials_in_payload": False, "real_customer_data_in_payload": False},
    }


def write_plan(output_dir: Path, run_id: str | None = None) -> tuple[Path, str, dict[str, object]]:
    plan = build_plan(run_id)
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"op3-three-case-payload-plan-{plan['run_id']}.json"
    if path.exists():
        raise FileExistsError("refusing to overwrite an existing payload plan")
    path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path, sha256_file(path), plan


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "reports")
    parser.add_argument("--run-id")
    args = parser.parse_args()
    try:
        path, digest, plan = write_plan(args.output_dir, args.run_id)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "blocked", "reason_type": type(exc).__name__}), file=sys.stderr)
        return 2
    print(json.dumps({"status": plan["status"], "plan_path": path.as_posix(),
        "plan_sha256": digest, "run_id": plan["run_id"], "executable": False,
        "static_hashes": plan["payload_review"]["static_hash_count"],
        "old_hash_matches": plan["payload_review"]["old_review_static_hash_matches"],
        "dynamic_templates": plan["payload_review"]["dynamic_adjudicator_count"],
        "max_provider_requests": plan["scope"]["max_provider_requests"],
        "reserve_usd": plan["scope"]["reserve_ceiling_usd"], "inference_calls": 0}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

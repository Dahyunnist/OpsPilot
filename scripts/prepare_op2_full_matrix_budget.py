"""Build an offline, fail-closed budget plan for the OP-2 26 x 4 matrix."""

from __future__ import annotations

import argparse
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.op1_case_catalog import TARGET_COUNTS, validate_catalog


CATALOG_PATH = ROOT / "lab/scenarios/op1-case-catalog.json"
DEFAULT_OUTPUT = ROOT / "reports/op2-full-matrix-budget-plan.json"
STRATEGIES = ("rules", "single", "multi", "auto")
PROJECT_CAP_USD = Decimal("0.60")
INPUT_RATE_PER_MILLION = Decimal("0.30")
OUTPUT_RATE_PER_MILLION = Decimal("1.20")
MAX_SOURCE_COUNT = 4
MAX_PROMPT_UTF8_BYTES = 8192
INPUT_ESTIMATE_TOKENS = int(MAX_PROMPT_UTF8_BYTES * 1.2) + 256
MAX_COMPLETION_TOKENS = 512
OFFICIAL_PRICING_URL = "https://api-docs.deepseek.com/quick_start/pricing/"
OFFICIAL_MODEL_ALIAS_URL = "https://api-docs.deepseek.com/guides/agent_integrations/openclaw"


def _decimal_string(value: Decimal) -> str:
    return format(value.quantize(Decimal("0.00000001")), "f")


def build_matrix_plan(catalog: dict[str, Any], catalog_bytes: bytes | None = None) -> dict[str, Any]:
    errors = validate_catalog(catalog)
    if errors:
        raise ValueError("case catalog failed validation")
    cases = catalog["cases"]
    if len(cases) != 26:
        raise ValueError("full OP-2 matrix requires exactly 26 catalog cases")

    serialized = catalog_bytes or json.dumps(catalog, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode("utf-8")
    case_calls = {"rules": 0, "single": 1, "multi": MAX_SOURCE_COUNT + 1,
        "auto": MAX_SOURCE_COUNT + 1}
    totals = {strategy: len(cases) * case_calls[strategy] for strategy in STRATEGIES}
    maximum_requests = sum(totals.values())
    per_request_reserve = (
        Decimal(INPUT_ESTIMATE_TOKENS) * INPUT_RATE_PER_MILLION
        + Decimal(MAX_COMPLETION_TOKENS) * OUTPUT_RATE_PER_MILLION
    ) / Decimal(1_000_000)
    matrix_reserve = per_request_reserve * maximum_requests
    minimum_cap_gap = max(Decimal("0"), matrix_reserve - PROJECT_CAP_USD)

    rows = []
    compose_status_counts: dict[str, int] = {}
    for case in cases:
        kind = case["class"]
        compose_status = case["compose_status"]
        compose_status_counts[compose_status] = compose_status_counts.get(compose_status, 0) + 1
        reason = ("evidence_insufficient_case_has_no_matrix_snapshot" if kind == "insufficient"
            else "catalog_case_has_no_matrix_bound_frozen_snapshot")
        rows.append({
            "case_id": case["case_id"],
            "case_class": kind,
            "catalog_compose_status": compose_status,
            "matrix_snapshot_status": "missing",
            "matrix_snapshot_sha256": None,
            "model_matrix_eligible": False,
            "blocker": reason,
            "evidence_note": ("Evidence-insufficient contract fixture is not a case-bound immutable source snapshot."
                if kind == "insufficient" else
                "Catalog/Compose evidence is not a case-bound immutable telemetry snapshot for model replay."),
            "max_requests_by_strategy": dict(case_calls),
        })

    per_case_model_requests = sum(case_calls[strategy] for strategy in STRATEGIES if strategy != "rules")
    per_case_reserve = per_request_reserve * per_case_model_requests
    cap_feasible_case_count_before_prior_usage = int(PROJECT_CAP_USD // per_case_reserve)

    return {
        "schema_version": 1,
        "artifact_type": "op2_full_matrix_offline_budget_plan",
        "status": "blocked",
        "execution_authorized": False,
        "scope": "offline_preflight_only_no_model_calls_no_telemetry_upload",
        "source_catalog_sha256": hashlib.sha256(serialized).hexdigest(),
        "case_count": len(cases),
        "class_counts": dict(TARGET_COUNTS),
        "catalog_compose_status_counts": compose_status_counts,
        "matrix_snapshot_coverage": {
            "eligible_case_bound_snapshots": 0,
            "missing_case_bound_snapshots": len(cases),
            "existing_three_case_paid_subset_reused": False,
            "note": "The previously frozen three-case subset is not expanded or counted as matrix evidence.",
            "case_selection_status": "none_selected_no_case_bound_snapshots",
        },
        "strategies": list(STRATEGIES),
        "request_policy": {
            "basis": "conservative upper bound; four nonempty telemetry sources",
            "rules": "zero provider calls",
            "single": "at most one provider call per case",
            "multi": "at most one call per source plus one synthesis call",
            "auto": "upper bounded by the multi route until case evidence supports a narrower route",
            "max_requests_by_strategy": totals,
            "max_requests_total": maximum_requests,
            "actual_requests": None,
            "matrix_evaluations": len(cases) * len(STRATEGIES),
        },
        "token_and_price_caps": {
            "max_prompt_utf8_bytes_per_request": MAX_PROMPT_UTF8_BYTES,
            "estimated_input_tokens_upper": INPUT_ESTIMATE_TOKENS,
            "input_estimator": "int(prompt_utf8_bytes * 1.2) + 256, matching RunBudget reservation",
            "max_completion_tokens_per_request": MAX_COMPLETION_TOKENS,
            "route_token_budget": 2048,
            "planned_max_requests_per_case_by_strategy": case_calls,
            "input_byte_cap_enforced_by_current_paid_runner": False,
            "price_assumptions_usd_per_million": {
                "input": float(INPUT_RATE_PER_MILLION),
                "completion": float(OUTPUT_RATE_PER_MILLION),
                "basis": "official DeepSeek Flash peak cache-miss/input and output rates; checked 2026-12-02",
                "source": OFFICIAL_PRICING_URL,
            },
            "model_alias_evidence": {
                "legacy_id": "deepseek-v4-flash",
                "canonical_id": "deepseek-flash",
                "status": "officially_documented_legacy_alias",
                "source": OFFICIAL_MODEL_ALIAS_URL,
                "provider_model_list_rechecked": False,
            },
        },
        "peak_reserve_estimate": {
            "type": "conditional_upper_bound_if_prompt_byte_cap_is_enforced",
            "per_request_usd": _decimal_string(per_request_reserve),
            "by_strategy_usd": {
                strategy: _decimal_string(per_request_reserve * totals[strategy])
                for strategy in STRATEGIES
            },
            "matrix_total_usd": _decimal_string(matrix_reserve),
            "project_cap_usd": _decimal_string(PROJECT_CAP_USD),
            "minimum_gap_over_cap_before_prior_usage_usd": _decimal_string(minimum_cap_gap),
            "cap_feasible_case_count_before_prior_usage": cap_feasible_case_count_before_prior_usage,
            "cap_feasible_subset_case_ids": [],
            "cap_feasible_subset_status": "not_selected_no_case_bound_snapshots",
            "per_case_non_rules_strategy_reserve_usd": _decimal_string(per_case_reserve),
            "prior_ledger_read": False,
            "current_remaining_cap": "not_checked_private_ledger_not_read",
            "actual_peak_reserve": None,
        },
        "blockers": [
            "No case-bound frozen evidence snapshots are registered for the 26 catalog cases.",
            "The current paid runner only accepts the previously frozen three-case subset.",
            "The planned 8192-byte prompt limit is not enforced by the current paid runner; cost is conditional, not a hard maximum.",
            "Projected upper-bound reserve exceeds the project cap before any prior usage is counted.",
            "No cap-feasible representative case subset can be selected until immutable case-bound snapshots exist.",
        ],
        "cases": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=CATALOG_PATH)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    catalog_path = args.catalog.resolve()
    output_path = args.output if args.output.is_absolute() else ROOT / args.output
    if not catalog_path.is_relative_to(ROOT) or not output_path.resolve().is_relative_to(ROOT):
        parser.error("catalog and output must stay inside repository")
    catalog_bytes = catalog_path.read_bytes()
    catalog = json.loads(catalog_bytes)
    plan = build_matrix_plan(catalog, catalog_bytes)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": plan["status"], "cases": plan["case_count"],
        "max_requests": plan["request_policy"]["max_requests_total"],
        "reserve_usd": plan["peak_reserve_estimate"]["matrix_total_usd"],
        "minimum_cap_gap_usd": plan["peak_reserve_estimate"]["minimum_gap_over_cap_before_prior_usage_usd"],
        "eligible_snapshots": plan["matrix_snapshot_coverage"]["eligible_case_bound_snapshots"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

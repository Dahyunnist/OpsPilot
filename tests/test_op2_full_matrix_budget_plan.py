import json
from decimal import Decimal
from pathlib import Path

import pytest

from scripts.prepare_op2_full_matrix_budget import build_matrix_plan
from scripts.evaluate_op2_frozen import (
    _canonical_flash_model_id,
    _provider_lists_configured_flash_model,
)


ROOT = Path(__file__).resolve().parents[1]


def test_full_matrix_plan_is_blocked_without_case_bound_snapshots():
    raw = (ROOT / "lab/scenarios/op1-case-catalog.json").read_bytes()
    plan = build_matrix_plan(json.loads(raw), raw)
    published = json.loads((ROOT / "reports/op2-full-matrix-budget-plan.json").read_text(encoding="utf-8"))

    assert plan["status"] == "blocked"
    assert plan["execution_authorized"] is False
    assert plan["case_count"] == 26
    assert plan["class_counts"] == {"determinable": 20, "insufficient": 6}
    assert plan["matrix_snapshot_coverage"]["eligible_case_bound_snapshots"] == 0
    assert plan["matrix_snapshot_coverage"]["missing_case_bound_snapshots"] == 26
    assert plan["matrix_snapshot_coverage"]["case_selection_status"] == "none_selected_no_case_bound_snapshots"
    assert all(row["matrix_snapshot_status"] == "missing" for row in plan["cases"])
    assert all(row["matrix_snapshot_sha256"] is None for row in plan["cases"])
    assert all(row["model_matrix_eligible"] is False for row in plan["cases"])
    assert sum(row["case_class"] == "insufficient" for row in plan["cases"]) == 6
    gate = published.pop("latest_read_only_gate")
    assert gate == {
        "observed_on": "2026-12-02",
        "approved_three_snapshot_hashes_match": True,
        "private_ignored_ledger_copy": "missing",
        "provider_balance_preflight": "blocked_network_error",
        "inference_requests": 0,
        "snapshot_or_prompt_sent": False,
        "matrix_scope_expanded": False,
        "account_level_values_published": False,
    }
    published["blockers"].remove(
        "Latest private ledger copy is unavailable and live provider balance could not be refreshed; paid evaluation remains blocked."
    )
    assert published == plan


def test_request_and_conditional_reserve_math_respects_cap_boundary():
    raw = (ROOT / "lab/scenarios/op1-case-catalog.json").read_bytes()
    plan = build_matrix_plan(json.loads(raw), raw)
    reserve = plan["peak_reserve_estimate"]

    assert plan["strategies"] == ["rules", "single", "multi", "auto"]
    assert plan["request_policy"]["max_requests_by_strategy"] == {
        "rules": 0, "single": 26, "multi": 130, "auto": 130
    }
    assert plan["request_policy"]["max_requests_total"] == 286
    assert plan["request_policy"]["actual_requests"] is None
    assert plan["token_and_price_caps"]["estimated_input_tokens_upper"] == 10086
    assert plan["token_and_price_caps"]["max_completion_tokens_per_request"] == 512
    assert plan["token_and_price_caps"]["input_byte_cap_enforced_by_current_paid_runner"] is False
    assert reserve["type"] == "conditional_upper_bound_if_prompt_byte_cap_is_enforced"
    assert reserve["per_request_usd"] == "0.00364020"
    assert reserve["matrix_total_usd"] == "1.04109720"
    assert reserve["minimum_gap_over_cap_before_prior_usage_usd"] == "0.44109720"
    assert reserve["cap_feasible_case_count_before_prior_usage"] == 14
    assert Decimal(reserve["per_case_non_rules_strategy_reserve_usd"]) * 14 <= Decimal("0.60")
    assert Decimal(reserve["per_case_non_rules_strategy_reserve_usd"]) * 15 > Decimal("0.60")
    assert reserve["cap_feasible_subset_case_ids"] == []
    assert reserve["prior_ledger_read"] is False
    assert reserve["current_remaining_cap"] == "not_checked_private_ledger_not_read"


def test_plan_contains_no_rules_contract_score_or_live_run_claim():
    raw = (ROOT / "lab/scenarios/op1-case-catalog.json").read_bytes()
    plan = build_matrix_plan(json.loads(raw), raw)
    serialized = json.dumps(plan, ensure_ascii=False).lower()

    assert "rules_score" not in serialized
    assert "exact_root_set_accuracy" not in serialized
    assert "agent_accuracy" not in serialized
    assert "provider_model_list_rechecked\": false" in serialized
    assert "no_model_calls_no_telemetry_upload" in serialized


def test_plan_rejects_wrong_case_count():
    raw = (ROOT / "lab/scenarios/op1-case-catalog.json").read_bytes()
    catalog = json.loads(raw)
    catalog["cases"].pop()
    with pytest.raises(ValueError, match="failed validation"):
        build_matrix_plan(catalog)


def test_flash_legacy_alias_is_exact_and_fail_closed():
    assert _canonical_flash_model_id("deepseek-v4-flash") == "deepseek-flash"
    assert _canonical_flash_model_id("deepseek-flash") == "deepseek-flash"
    assert _canonical_flash_model_id("deepseek-v4-flash-vision-exp") is None
    assert _canonical_flash_model_id("unknown-model") is None
    assert _canonical_flash_model_id(None) is None
    assert _provider_lists_configured_flash_model("deepseek-v4-flash", {"deepseek-flash"})
    assert _provider_lists_configured_flash_model("deepseek-flash", {"deepseek-v4-flash"})
    assert not _provider_lists_configured_flash_model("unknown-model", {"deepseek-flash"})
    assert not _provider_lists_configured_flash_model("deepseek-flash", {"another-model"})

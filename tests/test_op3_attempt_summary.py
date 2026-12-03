import json
from pathlib import Path


def test_public_attempt_summary_records_prompt_gate_without_private_data():
    path = Path(__file__).resolve().parents[1] / "reports/op3-three-case-attempt-20261203.json"
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["status"] == "partial_blocked_before_provider_egress"
    assert report["scope"]["case_ids"] == [
        "normal_slow_sql", "missing_pool_evidence", "contradictory_payment"]
    assert report["scope"]["strategies"] == ["rules", "single", "multi", "auto"]
    assert report["scope"]["max_provider_requests"] == 18
    assert report["execution"]["provider_request_attempts"] == 0
    assert report["execution"]["model_calls"] == 0
    assert report["execution"]["actual_run_cost_usd"] == 0
    assert report["execution"]["ledger_history_rewritten"] is False
    assert report["prompt_contract_check"]["reviewed_static_prompt_count"] == 15
    assert report["prompt_contract_check"]["current_static_prompt_count"] == 15
    assert report["prompt_contract_check"]["exact_hash_matches"] == 0
    assert report["strategy_outcomes"]["single"]["failed_cases"] == 3
    assert report["strategy_outcomes"]["multi"]["failed_cases"] == 3
    assert report["strategy_outcomes"]["auto"]["comparable_quality_metrics"] is False
    text = path.read_text(encoding="utf-8").lower()
    for forbidden in ("api_key", "account_balance", "cumulative_spend", "root_causes",
            "expected_evidence", "ledger_sha256", "csv"):
        assert forbidden not in text

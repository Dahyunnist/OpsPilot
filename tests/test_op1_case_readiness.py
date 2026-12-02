import json
from pathlib import Path

from scripts.classify_op1_case_readiness import classify


ROOT = Path(__file__).resolve().parents[1]


def test_readiness_groups_cover_existing_parameter_candidates_and_insufficient_cases():
    catalog = json.loads((ROOT / "lab/scenarios/op1-case-catalog.json").read_text(encoding="utf-8"))
    truth = json.loads((ROOT / "lab/scenarios/truth.json").read_text(encoding="utf-8"))
    script = (ROOT / "lab/run-scenario.ps1").read_text(encoding="utf-8-sig")

    report = classify(catalog, truth, script)

    assert report["counts"] == {
        "existing_injector": 12,
        "safe_parameterized": 8,
        "blocked_or_insufficient": 6,
    }
    assert report["compose_verified_count"] == 26
    assert report["scope"] == "static_mapping_only_no_compose_execution"
    assert report["model_matrix"] == "blocked_pending_private_budget_and_fresh_provider_preflight"
    assert {row["fault"] for row in report["groups"]["safe_parameterized"]} == {
        "dependency_timeout", "slow_sql", "inventory_latency", "retry_storm", "db_pool_exhaustion",
        "bad_release", "redis_unavailable", "payment_reject"}
    safe = {row["case_id"]: row for row in report["groups"]["safe_parameterized"]}
    assert safe["op1-variant-01"]["attempt_history"][0]["status"] == "failed"
    assert safe["op1-variant-01"]["compose_status"] == "verified"
    assert safe["op1-variant-07"]["attempt_history"][0]["status"] == "failed"
    assert safe["op1-variant-07"]["attempt_history"][1]["status"] == "passed"
    blocked = report["groups"]["blocked_or_insufficient"]
    assert len(blocked) == 6
    assert all(row["reason"] and row["required_fixture"] for row in blocked)
    assert all(row["compose_status"] == "verified" and row["compose_evidence_ref"] for row in blocked)
    assert sum(bool(row.get("offline_fixture_ref")) for row in blocked) == 6


def test_readiness_fails_closed_when_scenario_allowlist_is_missing():
    catalog = json.loads((ROOT / "lab/scenarios/op1-case-catalog.json").read_text(encoding="utf-8"))
    truth = json.loads((ROOT / "lab/scenarios/truth.json").read_text(encoding="utf-8"))
    try:
        classify(catalog, truth, "param([string]$Scenario)")
    except ValueError as exc:
        assert "no scenario allowlist" in str(exc)
    else:
        raise AssertionError("missing scenario allowlist must fail closed")

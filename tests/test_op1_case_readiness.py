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
        "parameterization_candidate": 8,
        "insufficient_evidence": 6,
    }
    assert report["compose_verified_count"] == 2
    assert report["scope"] == "static_mapping_only_no_compose_execution"
    assert report["model_matrix"] == "blocked_pending_private_budget_and_fresh_provider_preflight"
    assert all(
        row["reason"] == "catalog_variant_has_no_runtime_parameter_contract"
        for row in report["groups"]["parameterization_candidate"]
    )


def test_readiness_fails_closed_when_scenario_allowlist_is_missing():
    catalog = json.loads((ROOT / "lab/scenarios/op1-case-catalog.json").read_text(encoding="utf-8"))
    truth = json.loads((ROOT / "lab/scenarios/truth.json").read_text(encoding="utf-8"))
    try:
        classify(catalog, truth, "param([string]$Scenario)")
    except ValueError as exc:
        assert "no scenario allowlist" in str(exc)
    else:
        raise AssertionError("missing scenario allowlist must fail closed")

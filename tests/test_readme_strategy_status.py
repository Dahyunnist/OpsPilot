import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_readme_strategy_table_matches_redacted_reports():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "(DEVELOPMENT.md)" in readme
    readme = (ROOT / "DEVELOPMENT.md").read_text(encoding="utf-8")
    rules = json.loads((ROOT / "reports/op2-synthetic-contract-rules-20261203.json").read_text(
        encoding="utf-8"))["summary"]
    model = json.loads((ROOT / "reports/op3-three-case-model-retest-2026-12-03.json").read_text(
        encoding="utf-8"))

    assert rules["per_class"]["determinable"]["exact_root_set_count"] == 4
    assert f"exact root set 4/20" in readme
    assert f"root P/R {rules['root_precision']:.3f}/{rules['root_recall']:.6f}" in readme
    assert f"evidence P/R {rules['evidence_precision']:.6f}/{rules['evidence_recall']:.3f}" in readme
    assert model["status"] == "completed"
    assert model["scope"]["provider_request_attempts"] == 18
    assert model["scope"]["max_provider_requests"] == 18
    assert model["budget"]["actual_run_peak_usd"] <= model["scope"]["run_reserve_usd"]
    summary = model["strategy_summary"]
    case_count = model["scope"]["cases"]
    for strategy, label in (("rules", "rules"), ("single", "single"),
                            ("multi", "multi-agent"), ("auto", "auto")):
        result = summary[strategy]
        calls = "0 新请求" if strategy == "auto" else str(result["model_calls"])
        if strategy == "auto":
            cost = "0 新费用"
            cost_estimate = result["incremental_cost_upper_bound_usd"]
        else:
            cost_estimate = result["cost_upper_bound_usd"]
            cost = f"{cost_estimate:.8f}" if cost_estimate else "0"
        row = (
            f"| {label} | {result['completed_cases']}/{case_count} | "
            f"{result['exact_root_set_successes']}/{case_count} | {result['top3_recall']:.3f} | "
            f"{result['evidence_precision']:.3f}/{result['evidence_recall']:.3f} | "
            f"{calls} | {cost} | {result['p95_latency_ms']:.4f} |"
        )
        assert row in readme
        assert cost_estimate >= 0

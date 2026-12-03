import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_readme_strategy_table_matches_redacted_reports():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    rules = json.loads((ROOT / "reports/op2-synthetic-contract-rules-20261203.json").read_text(
        encoding="utf-8"))["summary"]
    attempt = json.loads((ROOT / "reports/op3-three-case-execution-2026-12-03-retry.json").read_text(
        encoding="utf-8"))

    assert rules["per_class"]["determinable"]["exact_root_set_count"] == 4
    assert f"exact root set 4/20" in readme
    assert f"root P/R {rules['root_precision']:.3f}/{rules['root_recall']:.6f}" in readme
    assert f"evidence P/R {rules['evidence_precision']:.6f}/{rules['evidence_recall']:.3f}" in readme
    assert attempt["provider_request_attempts"] == 17
    assert attempt["strategy_summary"]["single"]["model_calls"] == 3
    assert attempt["strategy_summary"]["multi"]["model_calls"] == 12
    assert "single | 0/3 | 0/3 | 3 | 0.0368181 | 3 `transport_error`" in readme
    assert "multi | 0/3 | 0/3 | 12 | 0.0417753 | 12 `transport_error`" in readme
    assert "auto | 1/3（rules 路） | 1/3 | 0 | 0 | 2 `DuplicateBudgetRequest`" in readme

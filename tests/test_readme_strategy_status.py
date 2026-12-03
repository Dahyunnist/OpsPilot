import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_readme_strategy_table_matches_redacted_reports():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    rules = json.loads((ROOT / "reports/op2-synthetic-contract-rules-20261203.json").read_text(
        encoding="utf-8"))["summary"]
    attempt = json.loads((ROOT / "reports/op3-three-case-execution-rerun-4f584352-0deb-4c79-9c7a-706f1fa57fc5.json").read_text(
        encoding="utf-8"))

    assert rules["per_class"]["determinable"]["exact_root_set_count"] == 4
    assert f"exact root set 4/20" in readme
    assert f"root P/R {rules['root_precision']:.3f}/{rules['root_recall']:.6f}" in readme
    assert f"evidence P/R {rules['evidence_precision']:.6f}/{rules['evidence_recall']:.3f}" in readme
    assert attempt["provider_request_attempts"] == 17
    assert attempt["strategy_summary"]["single"]["completed_cases"] == 3
    assert attempt["strategy_summary"]["multi"]["completed_cases"] == 2
    assert "single | 3/3 | 1/3 | 3 | 0.01011154 | 无" in readme
    assert "multi | 2/3 | 1/3 | 14 | 0.019194 | 1 `response_schema:truncated_json`" in readme
    assert "auto | 3/3 | 1/3 | 0 新请求 | 0 新费用" in readme

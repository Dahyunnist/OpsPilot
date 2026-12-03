import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_readme_strategy_table_matches_redacted_reports():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    rules = json.loads((ROOT / "reports/op2-synthetic-contract-rules-20261203.json").read_text(
        encoding="utf-8"))["summary"]
    attempt = json.loads((ROOT / "reports/op3-three-case-attempt-20261203.json").read_text(
        encoding="utf-8"))

    assert rules["per_class"]["determinable"]["exact_root_set_count"] == 4
    assert f"exact root set 4/20" in readme
    assert f"root P/R {rules['root_precision']:.3f}/{rules['root_recall']:.6f}" in readme
    assert f"evidence P/R {rules['evidence_precision']:.6f}/{rules['evidence_recall']:.3f}" in readme
    assert attempt["execution"]["provider_request_attempts"] == 0
    assert attempt["execution"]["model_calls"] == 0
    assert "single | 未测 | 未测（0/3 完成） | 0" in readme
    assert "multi | 未测 | 未测（0/3 完成） | 0" in readme
    assert "auto | 未测 | 未测；1/3 仅为 rules 路完成 | 0" in readme
    assert "规则路结果不是 Auto Agent 成绩" in readme

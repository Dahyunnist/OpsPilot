from pathlib import Path

from opspilot.strategy_eval import _auto_route


ROOT = Path(__file__).resolve().parents[1]


def test_auto_route_escalates_only_for_independent_supported_hypotheses():
    assert _auto_route({"root_causes": ["known"]}) == "rules"
    assert _auto_route({"hypotheses": [{"support": True, "independent_sources": ["logs"]}]}) == "single"
    assert _auto_route({"hypotheses": [
        {"support": True, "independent_sources": ["logs", "traces"]},
        {"support": True, "independent_sources": ["metrics", "deployments"]},
    ]}) == "multi"
    assert _auto_route({"hypotheses": [{"support": False, "independent_sources": ["logs", "traces"]}]}) == "rules"


def test_catalog_contains_double_root_and_distinct_insufficient_evidence_contracts():
    import json
    catalog = json.loads((ROOT / "lab/scenarios/op1-case-catalog.json").read_text(encoding="utf-8"))
    double = next(case for case in catalog["cases"] if case["mechanism_family"] == "double_root")
    insufficient = [case for case in catalog["cases"] if case["class"] == "insufficient"]
    assert len(double["root_causes"]) == 2
    assert len(insufficient) == 6
    assert len({case["injection"]["fault"] for case in insufficient}) == 6
    assert any("truncated" in case["variant_rationale"] for case in insufficient)
    evidence_contracts = {tuple(case["expected_evidence"]) for case in insufficient}
    assert len(evidence_contracts) == 6
    assert ("logs.truncated=true", "logs.limit=1") in evidence_contracts
    assert ("trace.parent_id=missing", "trace.order_id=missing") in evidence_contracts

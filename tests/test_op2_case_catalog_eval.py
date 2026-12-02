import hashlib
import json
from pathlib import Path

from scripts.evaluate_op2_case_catalog import evaluate_catalog


ROOT = Path(__file__).resolve().parents[1]


def test_frozen_case_catalog_hash_and_rules_contract_metrics_are_reproducible():
    path = ROOT / "lab/scenarios/op1-case-catalog.json"
    raw = path.read_bytes()
    catalog = json.loads(raw)
    result = evaluate_catalog(catalog, raw)
    assert result["dataset_sha256"] == hashlib.sha256(raw).hexdigest()
    assert result["class_counts"] == {"determinable": 20, "insufficient": 6}
    assert result["rules"]["exact_root_set_accuracy_on_determinable"] == 1.0
    assert result["rules"]["evidence_precision"] == 1.0
    assert result["rules"]["evidence_recall"] == 1.0
    assert result["rules"]["insufficient_abstention_rate"] == 1.0
    assert result["rules"]["single_multi_auto"] == "pending_budget_and_approval"
    assert result["evaluation_scope"] == "self_generated_contract_fixture_only"
    assert result["compose_replay_count"] == 16


def test_insufficient_cases_have_no_root_prediction_or_evidence_references():
    path = ROOT / "lab/scenarios/op1-case-catalog.json"
    raw = path.read_bytes()
    result = evaluate_catalog(json.loads(raw), raw)
    rows = [row for row in result["case_results"] if row["class"] == "insufficient"]
    assert len(rows) == 6
    assert all(row["decision"] == "abstain" for row in rows)
    assert all(row["predicted_root_causes"] == [] and row["observed_evidence"] == [] for row in rows)

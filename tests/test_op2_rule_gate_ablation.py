import json
from pathlib import Path

from scripts.run_op2_synthetic_contract import generate, investigate
from scripts.op2_rule_gate_ablation import build_predictions, score_predictions

ROOT = Path(__file__).resolve().parents[1]


def test_gate_ablation_uses_same_frozen_hashes_and_keeps_baseline_failures(tmp_path):
    catalog_path = ROOT / "lab/scenarios/op1-case-catalog.json"
    snapshots = tmp_path / "snapshots"
    index = generate(catalog_path, snapshots, run_id="99999999-9999-4999-8999-999999999999")
    agent = investigate(snapshots, tmp_path / "agent.json")
    predictions = build_predictions(agent, index)
    frozen_predictions = tmp_path / "predictions.json"
    frozen_predictions.write_text(json.dumps(predictions), encoding="utf-8")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    report = score_predictions(json.loads(frozen_predictions.read_text(encoding="utf-8")), catalog)
    assert len(report["cases"]) == 104
    assert report["summary"]["baseline"]["abstentions"] == 22
    assert report["summary"]["baseline"]["exact_determinable"] == 4
    assert report["summary"]["baseline"]["fp"] == 0
    assert all(row["snapshot_sha256"] for row in report["cases"])
    assert all(report["summary"][name]["abstentions"] >= 6 for name in report["summary"])
    assert len({row["snapshot_sha256"] for row in predictions["cases"]}) == 26
    assert report["summary"]["without_source_gate"] == {
        "tp": 4, "fp": 2, "fn": 17, "abstentions": 22, "exact_determinable": 2}
    assert report["summary"]["without_support_gate"] == report["summary"]["baseline"]
    assert report["summary"]["without_counterevidence_gate"] == report["summary"]["baseline"]

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from opspilot.synthetic_snapshot import SYNTHETIC_GENERATOR_VERSION
from scripts.run_op2_synthetic_contract import generate
from scripts.prepare_op2_full_matrix_budget import build_matrix_plan


ROOT = Path(__file__).resolve().parents[1]
RUN_ID = "11111111-1111-4111-8111-111111111111"


def _bundle_sha(directory: Path, index: dict) -> str:
    digest = hashlib.sha256()
    for case in index["cases"]:
        digest.update((directory / case["snapshot"]).read_bytes())
    return digest.hexdigest()


def test_frozen_catalog_generates_repeatable_gold_blind_26_case_snapshots(tmp_path):
    catalog = ROOT / "lab/scenarios/op1-case-catalog.json"
    first_dir, second_dir = tmp_path / "first", tmp_path / "second"
    first = generate(catalog, first_dir, run_id=RUN_ID)
    second = generate(catalog, second_dir, run_id=RUN_ID)

    assert first["case_count"] == second["case_count"] == 26
    assert first["generator_version"] == second["generator_version"] == SYNTHETIC_GENERATOR_VERSION
    assert first["source_config_bundle_sha256"] == second["source_config_bundle_sha256"]
    assert first["gold_separation"] == "snapshot_generation_reads_case_id_injection_window_only"
    assert first["host_compose_run"] is second["host_compose_run"] is False
    assert _bundle_sha(first_dir, first) == _bundle_sha(second_dir, second)
    catalog_bytes = catalog.read_bytes()
    paid_plan = build_matrix_plan(json.loads(catalog_bytes), catalog_bytes)
    assert paid_plan["matrix_snapshot_coverage"]["eligible_case_bound_snapshots"] == 0
    assert paid_plan["matrix_snapshot_coverage"]["missing_case_bound_snapshots"] == 26
    assert all(case["model_matrix_eligible"] is False for case in paid_plan["cases"])
    for entry in first["cases"]:
        snapshot = json.loads((first_dir / entry["snapshot"]).read_text(encoding="utf-8"))
        assert snapshot["case_id"] == entry["case_id"]
        assert snapshot["source_config_sha256"] == entry["source_config_sha256"]
        assert snapshot["gold"] is None
        assert snapshot["truth_sha256"] is None
        assert snapshot["host_compose_run"] is False

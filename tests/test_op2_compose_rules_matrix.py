from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
import hashlib
import json
from pathlib import Path

import pytest

from scripts.run_op2_compose_rules_matrix import load_resume_results, select_cases
import scripts.evaluate_op2_compose_rules as rules_matrix
from scripts.evaluate_lab import _gold_evidence
from scripts.capture_lab_snapshot import _snapshot_manifest
from opspilot.synthetic_snapshot import build_synthetic_snapshot, project_case_input
from scripts.run_op2_synthetic_contract import _config_sha, generate, investigate, publish, score


ROOT = Path(__file__).resolve().parents[1]


def test_matrix_selects_three_pipeline_cases_before_all_twenty():
    catalog = json.loads((ROOT / "lab/scenarios/op1-case-catalog.json").read_text(encoding="utf-8"))
    first = select_cases(catalog, run_all=False, limit=3)
    all_cases = select_cases(catalog, run_all=True, limit=3)
    assert len(first) == 3
    assert len(all_cases) == 20
    assert [case["case_id"] for case in first] == [case["case_id"] for case in all_cases[:3]]


def test_matrix_refuses_incomplete_determinable_catalog():
    with pytest.raises(ValueError, match="20 unique determinable"):
        select_cases({"cases": []}, run_all=True, limit=3)


def test_projection_never_reads_gold_fields_and_snapshot_contains_no_gold():
    class GoldGuard(Mapping):
        data = {"case_id": "synthetic-1", "injection": {"service": "orders", "operation": "postgres.query",
            "fault": "slow_sql", "parameters": {}}, "window_seconds": 30,
            "root_causes": ["should_not_be_read"], "expected_evidence": ["should_not_be_read"],
            "insufficiency_reason": "should_not_be_read"}

        def __getitem__(self, key):
            if key not in {"case_id", "injection", "window_seconds"}:
                raise AssertionError(f"gold field read: {key}")
            return self.data[key]

        def __iter__(self):
            return iter(self.data)

        def __len__(self):
            return len(self.data)

    projected = project_case_input(GoldGuard())
    snapshot = build_synthetic_snapshot(projected, start="2026-10-23T10:00:00Z", run_id="run-a",
        source_config_sha256=_config_sha(projected))
    assert snapshot["artifact_type"] == "scenario_generated_synthetic_contract"
    assert snapshot["host_compose_run"] is False
    assert snapshot["truth_sha256"] is None and snapshot["gold"] is None
    assert "should_not_be_read" not in json.dumps(snapshot)


def test_all_26_catalog_cases_have_independent_gold_blind_synthetic_projection():
    catalog = json.loads((ROOT / "lab/scenarios/op1-case-catalog.json").read_text(encoding="utf-8"))
    snapshots = []
    for index, case in enumerate(catalog["cases"]):
        projected = project_case_input(case)
        run_id = f"synthetic-{index:02d}-{hashlib.sha256(case['case_id'].encode()).hexdigest()[:12]}"
        snapshot = build_synthetic_snapshot(projected, start="2026-10-23T10:00:00Z", run_id=run_id,
            source_config_sha256=_config_sha(projected))
        snapshots.append(snapshot)
    assert len(snapshots) == 26
    assert len({item["run_id"] for item in snapshots}) == 26
    assert sum(item["artifact_type"] == "scenario_generated_synthetic_contract" for item in snapshots) == 26
    assert all(item["host_compose_run"] is False and item["model_calls"] == 0 for item in snapshots)
    assert all("root_causes" not in json.dumps(item) and "expected_evidence" not in json.dumps(item) for item in snapshots)


def test_synthetic_snapshot_refuses_case_without_injection_parameters():
    with pytest.raises(ValueError, match="lacks independent synthetic injection"):
        project_case_input({"case_id": "no-config", "window_seconds": 30,
            "root_causes": ["do-not-infer"], "expected_evidence": ["do-not-infer"]})


def test_synthetic_variant_applies_injection_parameters_without_gold():
    catalog = json.loads((ROOT / "lab/scenarios/op1-case-catalog.json").read_text(encoding="utf-8"))
    variant = next(case for case in catalog["cases"] if case["case_id"] == "op1-variant-06")
    projected = project_case_input(variant)
    snapshot = build_synthetic_snapshot(projected,
        start="2026-12-02T00:00:00Z", run_id="variant-run", source_config_sha256=_config_sha(projected))
    deployment = snapshot["deployments"]["records"][0]
    error = snapshot["logs"]["records"][0]
    assert deployment["attributes"]["version"] == "v3"
    assert error["raw"]["attributes"]["dependency_host"] == "inventory-v3"
    assert error["raw"]["service_version"] == "v3"
    assert "root_causes" not in json.dumps(snapshot)


def test_synthetic_contract_rejects_unreviewed_injection_parameter():
    case = {"case_id": "config-unknown", "injection": {"service": "orders",
        "operation": "postgres.query", "fault": "slow_sql", "parameters": {"invented_signal": True}},
        "window_seconds": 30}
    with pytest.raises(ValueError, match="no reviewed synthetic contract"):
        projected = project_case_input(case)
        build_synthetic_snapshot(projected, start="2026-12-02T00:00:00Z", run_id="unknown",
            source_config_sha256=_config_sha(projected))


def test_three_stage_contract_pipeline_freezes_then_investigates_then_scores(tmp_path):
    catalog_path = ROOT / "lab/scenarios/op1-case-catalog.json"
    snapshot_dir = tmp_path / "snapshots"
    agent_path = tmp_path / "agent-output.json"
    score_path = tmp_path / "score.json"
    fixed_run_id = "00000000-0000-4000-8000-000000000026"
    index = generate(catalog_path, snapshot_dir, run_id=fixed_run_id)
    assert index["case_count"] == 26
    assert index["host_compose_run"] is False
    assert len({row["snapshot_sha256"] for row in index["cases"]}) == 26
    assert len({row["seed"] for row in index["cases"]}) == 26
    assert len({row["window"]["start"] for row in index["cases"]}) == 26
    assert all(row["source_config_sha256"] and row["generator_version"] for row in index["cases"])
    assert all(len(row["reproduction_commands"]) == 3 for row in index["cases"])
    replay_index = generate(catalog_path, tmp_path / "replay", run_id=fixed_run_id)
    assert [row["snapshot_sha256"] for row in replay_index["cases"]] == [
        row["snapshot_sha256"] for row in index["cases"]]

    agent_output = investigate(snapshot_dir, agent_path)
    assert len(agent_output["cases"]) == 26
    assert agent_output["model_calls"] == 0
    assert "truth" not in json.dumps(agent_output).lower()

    report = score(agent_path, snapshot_dir, catalog_path, score_path)
    assert report["evaluation_scope"] == "scenario-generated synthetic contract"
    assert report["host_compose_cases"] == 0
    assert report["production_generalization_claim"] is False
    assert len(report["cases"]) == 26
    assert report["summary"]["exact_root_set_count"] == 4
    assert report["summary"]["failure_case_count"] == 16
    assert len(report["failure_cases"]) == 16
    assert report["summary"]["insufficient_abstention_count"] == 6
    assert report["summary"]["insufficient_count"] == 6
    assert report["summary"]["root_precision"] == 1.0
    assert report["summary"]["root_recall"] == pytest.approx(4 / 21)
    assert report["summary"]["evidence_precision"] == pytest.approx(1.0)
    assert report["summary"]["evidence_recall"] == pytest.approx(19 / 37)
    assert report["summary"]["per_class"]["determinable"]["abstention_count"] == 16
    assert report["summary"]["per_class"]["determinable"]["wrong_root_case_count"] == 0
    assert report["summary"]["per_class"]["insufficient"]["correct_abstention_count"] == 6
    assert "rules_p95_ms" in report["summary"]
    assert report["summary"]["rules_p95_ms"] > 0
    assert all(row["evaluation"]["strategies"]["rules"]["duration_ms"] > 0
               for row in agent_output["cases"])
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    case_by_id = {case["case_id"]: case for case in catalog["cases"]}
    failed_determinable = [row for row in report["cases"]
        if row["case_class"] == "determinable" and not row["metrics"]["exact_root_set"]]
    assert len(failed_determinable) == 16
    assert all(row["abstained"] and not row["wrong_root_case"] for row in failed_determinable)
    assert Counter(case_by_id[row["case_id"]]["injection"]["fault"] for row in failed_determinable) == {
        "bad_release": 1, "db_pool_exhaustion": 2, "dependency_timeout": 2,
        "double_root": 1, "inventory_depleted": 1, "inventory_latency": 2,
        "payment_reject": 2, "redis_unavailable": 2, "slow_sql": 2, "stale_inventory": 1,
    }
    public_path = tmp_path / "public-score.json"
    public = publish(score_path, snapshot_dir, agent_path, public_path)
    public_text = public_path.read_text(encoding="utf-8")
    assert public["snapshot_count"] == 26
    assert public["data_classification"] == "synthetic scenario"
    assert public["not_agent_accuracy"] is True
    assert "not agent accuracy" in public["metric_interpretation"]
    assert "op1-base-01" not in public_text
    assert "root_causes" not in public_text and "expected_evidence" not in public_text
    assert public["host_compose_cases"] == 0 and public["model_calls"] == 0
    assert public["summary"]["insufficient_count"] == 6
    assert public["failure_case_count"] == 16


def test_single_case_replay_is_bound_to_case_config_and_generator(tmp_path):
    catalog_path = ROOT / "lab/scenarios/op1-case-catalog.json"
    fixed = "00000000-0000-4000-8000-000000000003"
    index = generate(catalog_path, tmp_path / "single", case_id="op1-base-03", run_id=fixed)
    replay = generate(catalog_path, tmp_path / "single-replay", case_id="op1-base-03", run_id=fixed)
    assert index["case_count"] == 1
    row = index["cases"][0]
    replay_row = replay["cases"][0]
    assert row["case_id"] == "op1-base-03"
    assert row["generator_version"] == "opspilot-synthetic-snapshot-v2"
    assert row["source_config_sha256"] == replay_row["source_config_sha256"]
    assert row["snapshot_sha256"] == replay_row["snapshot_sha256"]
    assert "--case-id op1-base-03" in row["reproduction_commands"][0]
    assert "--run-id 00000000-0000-4000-8000-000000000003" in row["reproduction_commands"][0]
    result = investigate(tmp_path / "single", tmp_path / "agent.json")
    assert result["case_count"] == 1 and result["model_calls"] == 0
    scored = score(tmp_path / "agent.json", tmp_path / "single", catalog_path, tmp_path / "score.json")
    assert scored["status"] == "completed" and len(scored["cases"]) == 1


@pytest.mark.parametrize("tamper,reason", [
    ("run_id", "agent result does not match frozen case artifact"),
    ("case_id", "agent result does not match frozen case artifact"),
    ("snapshot_hash", "agent evaluation fingerprint or window differs from frozen input"),
    ("strategy_set", "agent result does not match frozen case artifact"),
    ("model_calls", "agent result does not match frozen case artifact"),
])
def test_independent_scorer_rejects_agent_output_detached_from_frozen_case(tmp_path, tamper, reason):
    catalog_path = ROOT / "lab/scenarios/op1-case-catalog.json"
    snapshot_dir = tmp_path / "snapshots"
    agent_path = tmp_path / "agent.json"
    generate(catalog_path, snapshot_dir, case_id="op1-base-03",
        run_id="00000000-0000-4000-8000-000000000003")
    investigate(snapshot_dir, agent_path)
    agent = json.loads(agent_path.read_text(encoding="utf-8"))
    row = agent["cases"][0]
    if tamper == "run_id":
        row["run_id"] = "another-run"
    elif tamper == "case_id":
        row["evaluation"]["case_id"] = "op1-base-04"
    elif tamper == "snapshot_hash":
        row["evaluation"]["snapshot_sha256"] = "0" * 64
    elif tamper == "strategy_set":
        row["evaluation"]["strategies"]["single"] = row["evaluation"]["strategies"]["rules"]
    elif tamper == "model_calls":
        row["evaluation"]["strategies"]["rules"]["model_calls"] = 1
    agent_path.write_text(json.dumps(agent), encoding="utf-8")
    with pytest.raises(ValueError, match=reason):
        score(agent_path, snapshot_dir, catalog_path, tmp_path / "score.json")


def test_full_matrix_resumes_only_successful_matching_synthetic_stage(tmp_path, monkeypatch):
    import scripts.run_op2_compose_rules_matrix as matrix_runner

    monkeypatch.setattr(matrix_runner, "ROOT", tmp_path)
    resume = tmp_path / "smoke"
    report_dir = tmp_path / "reports"
    resume.mkdir()
    report_dir.mkdir()
    result_path = report_dir / "case.json"
    result_path.write_text("{}", encoding="utf-8")
    matrix_run_id = "8f8e08ec-44bc-46fe-9c2e-7ccca516c115"
    project = matrix_runner.compose_project_name("matrix", matrix_run_id)
    (report_dir / "matrix.json").write_text(json.dumps({
        "status": "completed", "model_calls": 0, "matrix_run_id": matrix_run_id,
        "cases": [{"case_id": "op1-base-01", "status": "completed"}],
    }), encoding="utf-8")
    (resume / "execution.json").write_text(json.dumps({
        "artifact_type": "op2_synthetic_compose_rules_matrix_execution",
        "source_catalog_sha256": "a" * 64, "evaluation_exit_code": 0,
        "matrix_run_id": matrix_run_id, "compose_project": project, "project_volume_count": 2,
        "evaluation_report": "reports/matrix.json",
        "execution": [{"case_id": "op1-base-01", "exit_code": 0, "result": "reports/case.json"}],
    }), encoding="utf-8")
    assert load_resume_results(resume, "a" * 64, {"op1-base-01", "op1-base-02"}) == {
        "matrix_run_id": matrix_run_id, "compose_project": project,
        "runs": [("op1-base-01", result_path.resolve())]}
    with pytest.raises(ValueError, match="different frozen catalog"):
        load_resume_results(resume, "b" * 64, {"op1-base-01"})


def test_gold_evidence_supports_all_six_new_synthetic_root_labels():
    records = [
        {"source": "logs", "record_id": "cache", "service": "orders", "raw": {"message": "cache connection failed"}},
        {"source": "logs", "record_id": "duplicate", "service": "orders", "raw": {"message": "duplicate delivery replayed payment"}},
        {"source": "logs", "record_id": "empty", "service": "inventory", "raw": {"message": "inventory exhausted", "remaining": 0}},
        {"source": "traces", "record_id": "inventory-latency", "service": "inventory", "attributes": {"operation": "inventory/reserve", "duration_us": 900_000}},
        {"source": "logs", "record_id": "payment-reject", "service": "payment", "raw": {"message": "request returned an error response", "attributes": {"status": 429}}},
        {"source": "logs", "record_id": "stale", "service": "inventory", "raw": {"message": "inventory stale replica response"}},
    ]
    source_results = {name: {"records": []} for name in ("metrics", "logs", "traces", "deployments")}
    for row in records:
        source_results[row["source"]]["records"].append(row)
    expected = {
        "cache_dependency_unavailable": "cache",
        "duplicate_delivery": "duplicate",
        "inventory_capacity_exhausted": "empty",
        "inventory_dependency_latency": "inventory-latency",
        "payment_service_rejection": "payment-reject",
        "stale_inventory_replica": "stale",
    }
    for root, record_id in expected.items():
        assert record_id in _gold_evidence([root], source_results)


def test_rules_evaluator_scores_hash_bound_synthetic_snapshot_without_model(tmp_path, monkeypatch):
    monkeypatch.setattr(rules_matrix, "ROOT", tmp_path)
    case_id = "op1-variant-03"
    run_id = "8f8e08ec-44bc-46fe-9c2e-7ccca516c115"
    seed = 143276
    start = "2026-10-23T10:00:00Z"
    end = "2026-10-23T10:10:00Z"
    metrics = [
        {"source": "metrics", "record_id": "duration-start", "timestamp": "2026-10-23T10:01:00Z",
            "service": "orders", "attributes": {"name": "orders_duration_ms_sum", "version": "v1", "value": 1}},
        {"source": "metrics", "record_id": "duration-end", "timestamp": "2026-10-23T10:06:00Z",
            "service": "orders", "attributes": {"name": "orders_duration_ms_sum", "version": "v1", "value": 1800}},
    ]
    traces = [{"source": "traces", "record_id": "slow-query", "timestamp": "2026-10-23T10:05:00Z",
        "service": "orders", "trace_id": "trace-synthetic", "attributes": {
            "operation": "postgres.query", "duration_us": 1_600_000, "span_id": "query-span",
            "opspilot.order_id": "synthetic-order"}, "raw": {}}]
    sources = {
        "metrics": {"query": {"start": start, "end": end, "limit": 100}, "records": metrics},
        "logs": {"query": {"start": start, "end": end, "limit": 100}, "records": []},
        "traces": {"query": {"start": start, "end": end, "limit": 100}, "records": traces},
        "deployments": {"query": {"start": start, "end": end, "limit": 100}, "records": []},
    }
    run_result_path = tmp_path / "run.json"
    snapshot_path = tmp_path / "run.snapshot.json"
    manifest_path = snapshot_path.with_suffix(".run-manifest.json")
    snapshot_raw = json.dumps(sources, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    snapshot_path.write_bytes(snapshot_raw)
    digest = hashlib.sha256(snapshot_raw).hexdigest()
    manifest = _snapshot_manifest(snapshot_path, digest, sources, start, end, "completed",
        git_sha="b" * 40, run_id=run_id, case_id=case_id, seed=seed)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    run_result_path.write_text(json.dumps({"case_id": case_id, "run_id": run_id, "seed": seed,
        "status": "passed", "synthetic_only": True, "snapshot_sha256": digest}), encoding="utf-8")
    catalog = json.loads((ROOT / "lab/scenarios/op1-case-catalog.json").read_text(encoding="utf-8"))

    result = rules_matrix.evaluate_run_result(run_result_path, catalog)

    assert result["status"] == "completed"
    assert result["model_calls"] == 0 and result["cost_usd_estimate"] == 0
    assert result["prediction"]["root_causes"] == ["slow_database_query"]
    assert result["metrics"]["exact_root_set"] is True
    assert result["metrics"]["evidence_precision"] == 1.0
    assert result["metrics"]["evidence_recall"] == 1.0

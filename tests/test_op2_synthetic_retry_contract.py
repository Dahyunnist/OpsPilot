from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import pytest

from opspilot.strategy_eval import evaluate_snapshot
from opspilot.synthetic_snapshot import (
    SYNTHETIC_GENERATOR_VERSION,
    build_synthetic_snapshot,
)
from scripts.run_op2_synthetic_contract import investigate


def _config_sha(projected: dict) -> str:
    raw = json.dumps(projected, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def test_retry_fault_contract_emits_one_trace_per_configured_failed_attempt():
    projected = {"case_id": "synthetic-retry-contract", "window_seconds": 30,
        "injection": {"service": "orders", "operation": "payment.retry", "fault": "retry_storm",
            "parameters": {"retry_failures": 4}}}
    run_id = "22222222-2222-4222-8222-222222222222:synthetic-retry-contract"
    snapshot = build_synthetic_snapshot(projected, start="2026-12-02T00:00:00Z", run_id=run_id,
        source_config_sha256=_config_sha(projected))
    sources = {name: snapshot[name] for name in ("metrics", "logs", "traces", "deployments")}
    result = evaluate_snapshot(projected["case_id"], snapshot["window"]["start"], snapshot["window"]["end"],
        sources, strategies=("rules",), retry_truncated=False)

    logs = sources["logs"]["records"]
    payment_spans = [row for row in sources["traces"]["records"]
        if row.get("attributes", {}).get("operation") == "payment/charge"]
    retry = next(item for item in result["rules_diagnostic"]["hypotheses"]
        if item["id"] == "retry_amplification")
    assert len(logs) == 4
    assert len(payment_spans) == 4
    assert retry["independent_sources"] == ["logs", "traces"]
    assert retry["confidence"] == "high"
    assert "retry_amplification" in result["strategies"]["rules"]["prediction"]["root_causes"]
    assert result["strategies"]["rules"]["model_calls"] == 0


def test_investigator_rejects_tampered_frozen_synthetic_snapshot(tmp_path):
    projected = {"case_id": "synthetic-cache-contract", "window_seconds": 30,
        "injection": {"service": "orders", "operation": "redis.connect", "fault": "redis_unavailable",
            "parameters": {"redis_failure_mode": "unresolved_host"}}}
    matrix_run_id = "33333333-3333-4333-8333-333333333333"
    run_id = f"{matrix_run_id}:{projected['case_id']}"
    start = datetime(2026, 12, 2, tzinfo=timezone.utc)
    snapshot = build_synthetic_snapshot(projected, start=start.isoformat().replace("+00:00", "Z"),
        run_id=run_id, source_config_sha256=_config_sha(projected))
    path = tmp_path / "case.snapshot.json"
    frozen_bytes = (json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    path.write_bytes(frozen_bytes)
    row = {"case_id": projected["case_id"], "run_id": run_id, "seed": snapshot["seed"],
        "window": snapshot["window"], "source_config_sha256": snapshot["source_config_sha256"],
        "generator_version": SYNTHETIC_GENERATOR_VERSION, "snapshot": path.name,
        "snapshot_sha256": hashlib.sha256(frozen_bytes).hexdigest(), "reproduction_commands": []}
    index = {"artifact_type": "scenario_generated_synthetic_contract", "status": "frozen",
        "generator_version": SYNTHETIC_GENERATOR_VERSION, "matrix_run_id": matrix_run_id,
        "source_config_bundle_sha256": _config_sha(projected), "case_count": 1,
        "host_compose_run": False, "model_calls": 0, "cases": [row]}
    (tmp_path / "snapshot-index.json").write_text(json.dumps(index), encoding="utf-8")
    path.write_bytes(frozen_bytes + b" ")

    with pytest.raises(ValueError, match="snapshot hash mismatch"):
        investigate(tmp_path, tmp_path / "agent-output.json")


def test_public_summary_keeps_old_metrics_bound_to_v1_after_v2_fix():
    report_path = Path(__file__).resolve().parents[1] / "reports/op2-synthetic-contract-rules-20261202.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["generator_version"] == SYNTHETIC_GENERATOR_VERSION
    assert report["version_comparison"]["baseline_generator_version"] == "opspilot-synthetic-snapshot-v1"
    assert report["version_comparison"]["current_generator_version"] == SYNTHETIC_GENERATOR_VERSION
    assert report["not_agent_accuracy"] is True


def test_latest_quantitative_summary_is_synthetic_only_and_reports_full_metrics():
    report_path = Path(__file__).resolve().parents[1] / "reports/op2-synthetic-contract-rules-20261203.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    summary = report["summary"]
    assert report["status"] == "completed"
    assert report["evaluation_scope"] == "scenario-generated synthetic contract"
    assert report["snapshot_count"] == 26
    assert report["host_compose_cases"] == 0
    assert report["model_calls"] == 0
    assert report["not_agent_accuracy"] is True
    assert summary["per_class"]["determinable"]["exact_root_set_count"] == 4
    assert summary["per_class"]["determinable"]["abstention_count"] == 16
    assert summary["per_class"]["determinable"]["wrong_root_case_count"] == 0
    assert summary["per_class"]["insufficient"]["correct_abstention_count"] == 6
    assert summary["root_precision"] == 1.0
    assert summary["root_recall"] == pytest.approx(4 / 21)
    assert summary["evidence_precision"] == pytest.approx(37 / 39)
    assert summary["evidence_recall"] == 1.0
    assert summary["rules_p95_ms"] > 0
    serialized = report_path.read_text(encoding="utf-8").lower()
    assert "root_causes" not in serialized
    assert "expected_evidence" not in serialized

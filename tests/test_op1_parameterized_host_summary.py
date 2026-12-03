from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_parameterized_host_summary_contains_only_redacted_pass_evidence():
    report = json.loads((ROOT / "reports/op1-parameterized-host-matrix-summary.json").read_text(encoding="utf-8"))
    assert report["status"] == "passed"
    assert report["synthetic_only"] is True
    assert report["case_count"] == 8
    assert report["cleanup"] == {
        "isolated_compose_projects": True,
        "existing_container_set_unchanged": True,
        "volumes_deleted": False,
    }
    assert all(row["status"] == "verified" and row["model_calls"] == 0 for row in report["verified_cases"])
    assert all(row["http_statuses"][0] == 200 and row["http_statuses"][2] == 200 for row in report["verified_cases"])
    assert all(row["fault_log_correlated"] and row["fault_trace_correlated"] for row in report["verified_cases"])
    assert all(row["expected_deployment_version_observed"] for row in report["verified_cases"])
    def keys(value):
        if isinstance(value, dict):
            for key, child in value.items():
                yield key
                yield from keys(child)
        elif isinstance(value, list):
            for child in value:
                yield from keys(child)

    forbidden = {"order_id", "trace_id", "span_id", "compose_project", "account", "ledger_path", "csv_path"}
    assert not forbidden.intersection(keys(report))


def test_pending_host_summary_preserves_failed_attempt_and_complete_recovery():
    report = json.loads((ROOT / "reports/op1-pending-host-matrix-summary.json").read_text(encoding="utf-8"))
    assert report["status"] == "passed"
    assert report["synthetic_only"] is True
    assert report["case_count"] == 7
    assert report["preserved_failure_history"]["initial_matrix_status"] == "failed"
    assert report["preserved_failure_history"]["recheck_status"] == "passed"
    assert len(report["preserved_failure_history"]["cases"]) == 3
    assert all(row["status"] == "verified" for row in report["verified_cases"])
    assert all(row["required_signal_count"] == row["observed_signal_count"] for row in report["verified_cases"])
    assert all(row["fault_logs_observed"] and row["fault_traces_observed"] for row in report["verified_cases"])
    assert all(row["recovery_http_status"] == 200 and row["recovery_logs_observed"] for row in report["verified_cases"])
    assert report["cleanup"]["existing_container_set_unchanged"] is True
    assert report["cleanup"]["volume_deletion"] is False
    def keys(value):
        if isinstance(value, dict):
            for key, child in value.items():
                yield key
                yield from keys(child)
        elif isinstance(value, list):
            for child in value:
                yield from keys(child)
    forbidden = {"order_id", "trace_id", "span_id", "compose_project", "account", "ledger_path", "csv_path"}
    assert not forbidden.intersection(keys(report))

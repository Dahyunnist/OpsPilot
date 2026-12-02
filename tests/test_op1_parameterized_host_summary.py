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

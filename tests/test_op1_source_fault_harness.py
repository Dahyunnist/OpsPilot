from scripts.op1_source_fault_harness import FAULTS, run_all_source_faults


def test_six_source_faults_are_observed_through_loopback_http():
    matrix = run_all_source_faults()
    observed = {row["fault"]: row for row in matrix["cases"]}
    assert matrix["status"] == "passed"
    assert matrix["case_count"] == len(FAULTS)
    assert set(observed) == FAULTS
    assert all(row["status"] == "passed" for row in observed.values())
    assert all(row["request_count"] > 0 for row in observed.values())
    assert all(row["compose_status"] == "pending" and row["model_calls"] == 0 for row in observed.values())
    assert observed["logs_unavailable"]["source_status"] == "error"
    assert observed["trace_export_delay"]["source_status"] == "empty"
    assert observed["trace_export_delay"]["evidence"]["recovered"] is True
    assert observed["metrics_unavailable"]["source_status"] == "error"
    assert observed["deployment_gap"]["source_status"] == "empty"
    assert observed["logs_truncated"]["source_status"] == "truncated"
    assert observed["orphan_trace"]["source_status"] == "orphaned"
    assert observed["orphan_trace"]["evidence"]["decision"] == "abstain"
    assert all(row["investigation"]["decision"] == "abstain" for row in observed.values())
    assert all(row["investigation"]["root_cause_count"] == 0 for row in observed.values())
    assert all(row["case_id"].startswith("op1-insufficient-") for row in observed.values())

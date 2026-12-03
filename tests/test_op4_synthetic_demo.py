import pytest

from scripts.op4_synthetic_demo import build_report, validate_result


def test_demo_report_has_stable_binding_and_test_only_rollback_scope():
    report = build_report()
    assert report["synthetic_only"] is True
    assert report["run_id"].startswith("op4-demo-run-")
    assert report["incident_id"].startswith("op4-demo-")
    assert report["recommendation"]["action"] == "rollback_release"
    assert report["recommendation"]["target"] == "orders"
    assert report["recommendation"]["environment"] == "test"
    assert report["evidence_refs"][0]["record_id"] == report["query_trace"][0]["records"][0]["record_id"]


def test_demo_verifier_requires_simulated_only_audit_and_zero_external_calls():
    report = build_report()
    result = {"status": "simulated_execution", "action": "rollback_release", "target": "orders",
        "environment": "test", "external_system_calls": 0, "external_writes": 0,
        "rollback_verification": {"status": "simulated_pass", "real_environment_verified": False}}
    event = {"event_type": "dry_run_completed", "status": "simulated_execution",
        "case_id": report["incident_id"], "external_system_calls": 0, "external_writes": 0}
    validate_result(report, result, event)
    result["rollback_verification"]["real_environment_verified"] = True
    with pytest.raises(ValueError, match="rollback verification"):
        validate_result(report, result, event)

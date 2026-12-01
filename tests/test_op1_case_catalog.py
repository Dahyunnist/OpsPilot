from copy import deepcopy

from scripts.op1_case_catalog import build_summary, validate_catalog


def make_catalog():
    cases = []
    for index in range(20):
        cases.append({
            "case_id": f"det-{index:02}", "class": "determinable",
            "mechanism": f"mechanism-{index:02}",
            "injection": {"service": f"service-{index:02}", "operation": f"operation-{index:02}", "fault": f"fault-{index:02}"},
            "expected_evidence": [f"signal-{index:02}"], "window_seconds": 30,
            "regression_id": f"test_det_{index:02}", "compose_status": "pending",
            "root_causes": [f"cause-{index:02}"],
        })
    for index in range(6):
        cases.append({
            "case_id": f"ins-{index:02}", "class": "insufficient",
            "mechanism": f"insufficient-mechanism-{index:02}",
            "injection": {"service": f"ins-service-{index:02}", "operation": f"ins-operation-{index:02}", "fault": f"ins-fault-{index:02}"},
            "expected_evidence": [f"missing-signal-{index:02}"], "window_seconds": 30,
            "regression_id": f"test_ins_{index:02}", "compose_status": "pending",
            "insufficiency_reason": f"missing independent source {index:02}",
        })
    return {"schema_version": 1, "cases": cases}


def test_catalog_accepts_20_determinable_and_6_insufficient_unique_cases():
    catalog = make_catalog()
    assert validate_catalog(catalog) == []
    summary = build_summary(catalog)
    assert summary["status"] == "passed"
    assert summary["class_counts"] == {"determinable": 20, "insufficient": 6}
    assert summary["compose_replays_required"] == 26


def test_catalog_rejects_duplicate_mechanism_injection_and_missing_insufficiency_reason():
    catalog = make_catalog()
    catalog["cases"][1]["mechanism"] = catalog["cases"][0]["mechanism"]
    catalog["cases"][1]["injection"] = deepcopy(catalog["cases"][0]["injection"])
    del catalog["cases"][20]["insufficiency_reason"]
    errors = validate_catalog(catalog)
    assert any("duplicate mechanism" in error for error in errors)
    assert any("duplicates an injection" in error for error in errors)
    assert any("insufficient case requires insufficiency_reason" in error for error in errors)


def test_catalog_rejects_wrong_counts_and_unbounded_evidence_window():
    catalog = make_catalog()
    catalog["cases"].pop()
    catalog["cases"][0]["window_seconds"] = 301
    errors = validate_catalog(catalog)
    assert "catalog must contain exactly 26 cases" in errors
    assert "catalog class counts must be 20 determinable and 6 insufficient" in errors
    assert any("window_seconds must be between 1 and 300" in error for error in errors)

from copy import deepcopy

from scripts.op1_case_catalog import build_summary, generate_catalog, validate_catalog


def test_catalog_accepts_20_determinable_and_6_insufficient_unique_cases():
    catalog = generate_catalog()
    assert validate_catalog(catalog) == []
    summary = build_summary(catalog)
    assert summary["status"] == "passed"
    assert summary["class_counts"] == {"determinable": 20, "insufficient": 6}
    assert summary["compose_replays_required"] == 26
    assert summary["unique_mechanism_count"] == 26
    assert summary["unique_injection_count"] == 26
    assert summary["high_repeat_risk_count"] == 8
    assert summary["explicit_injector_mapping_count"] == 6


def test_catalog_rejects_duplicate_mechanism_injection_and_missing_insufficiency_reason():
    catalog = generate_catalog()
    catalog["cases"][1]["mechanism"] = catalog["cases"][0]["mechanism"]
    catalog["cases"][1]["injection"] = deepcopy(catalog["cases"][0]["injection"])
    del catalog["cases"][20]["insufficiency_reason"]
    errors = validate_catalog(catalog)
    assert any("duplicate mechanism" in error for error in errors)
    assert any("duplicates an injection" in error for error in errors)
    assert any("insufficient case requires insufficiency_reason" in error for error in errors)


def test_catalog_rejects_wrong_counts_and_unbounded_evidence_window():
    catalog = generate_catalog()
    catalog["cases"].pop()
    catalog["cases"][0]["window_seconds"] = 301
    errors = validate_catalog(catalog)
    assert "catalog must contain exactly 26 cases" in errors
    assert "catalog class counts must be 20 determinable and 6 insufficient" in errors
    assert any("window_seconds must be between 1 and 300" in error for error in errors)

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
    assert summary["explicit_injector_mapping_count"] == 16


def test_base_catalog_cases_map_one_to_one_to_truth_and_scenario_injectors():
    import json
    import re
    from pathlib import Path
    from scripts.run_op1_catalog_case import ALLOWED_INJECTORS

    root = Path(__file__).resolve().parents[1]
    catalog = json.loads((root / "lab/scenarios/op1-case-catalog.json").read_text(encoding="utf-8"))
    truth = json.loads((root / "lab/scenarios/truth.json").read_text(encoding="utf-8"))
    scenario_script = (root / "lab/run-scenario.ps1").read_text(encoding="utf-8-sig")
    validate_set = re.search(r'ValidateSet\(([^)]*)\)', scenario_script)
    assert validate_set
    supported_faults = set(re.findall(r'"([a-z0-9_]+)"', validate_set.group(1))) - {"none"}
    truth_by_fault = {case["fault"]: case for case in truth["cases"]}
    bases = [case for case in catalog["cases"] if case["case_id"].startswith("op1-base-")]
    assert len(bases) == len(truth_by_fault) == 12
    assert {case["injection"]["fault"] for case in bases} == set(truth_by_fault)
    assert set(truth_by_fault) <= ALLOWED_INJECTORS
    for case in bases:
        fault = case["injection"]["fault"]
        assert fault in supported_faults
        adapter = "run-op1-case.ps1" if fault == "bad_release" else "run-scenario.ps1"
        assert case["executor"] == {"injector": fault, "adapter": adapter}
        assert case["expected_evidence"] == truth_by_fault[fault]["must_observe"]
    mapped_variants = {case["case_id"] for case in catalog["cases"]
        if case["case_id"].startswith("op1-variant-")
        and case.get("executor", {}).get("adapter") == "run-op1-case.ps1"}
    assert mapped_variants == {"op1-variant-02", "op1-variant-03", "op1-variant-04", "op1-variant-05"}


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


def test_pending_cases_without_executor_name_blocker_and_required_fixture():
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    path = root / "lab/scenarios/op1-case-catalog.json"
    catalog = json.loads(path.read_text(encoding="utf-8"))
    pending = [case for case in catalog["cases"] if case["compose_status"] == "pending"]
    unmapped = [case for case in pending if not case.get("executor")]
    assert len(pending) == len(unmapped) == 10
    assert all(case.get("execution_blocker") and case.get("required_fixture") for case in unmapped)
    insufficient = [case for case in unmapped if case["class"] == "insufficient"]
    assert len(insufficient) == 6
    assert all(case["offline_fixture_ref"] == "tests/test_op2_route_only_and_contract_coverage.py" for case in insufficient)

    broken = deepcopy(catalog)
    target = next(case for case in broken["cases"] if case["case_id"] == "op1-variant-01")
    target.pop("required_fixture")
    assert any("pending case without executor requires required_fixture" in error for error in validate_catalog(broken))

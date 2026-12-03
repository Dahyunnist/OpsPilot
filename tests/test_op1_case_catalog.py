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
    assert summary["explicit_injector_mapping_count"] == 20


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
    assert mapped_variants == {f"op1-variant-{index:02d}" for index in range(1, 9)}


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
    catalog = generate_catalog()
    pending = [case for case in catalog["cases"] if case["compose_status"] == "pending"]
    unmapped = [case for case in pending if not case.get("executor")]
    assert len(pending) == 26
    assert len(unmapped) == 6
    assert all(case.get("execution_blocker") and case.get("required_fixture") for case in unmapped)
    insufficient = [case for case in unmapped if case["class"] == "insufficient"]
    assert len(insufficient) == 6
    assert all(case["offline_fixture_ref"] == "tests/test_op1_source_fault_harness.py" for case in insufficient)

    broken = deepcopy(catalog)
    target = next(case for case in broken["cases"] if case["case_id"] == "op1-insufficient-01")
    target.pop("required_fixture")
    assert any("pending case without executor requires required_fixture" in error for error in validate_catalog(broken))


def test_verified_insufficient_cases_have_bound_compose_report_and_abstain():
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    catalog = json.loads((root / "lab/scenarios/op1-case-catalog.json").read_text(encoding="utf-8"))
    verified = [case for case in catalog["cases"] if case["class"] == "insufficient"]
    assert len(verified) == 6
    assert all(case["compose_status"] == "verified" for case in verified)
    for case in verified:
        report_path = root / case["compose_evidence_ref"]
        serialized = report_path.read_text(encoding="utf-8")
        report = json.loads(serialized)
        row = next(item for item in report["cases"] if item["case_id"] == case["case_id"])
        assert report["status"] == "passed"
        assert row["status"] == "passed"
        assert row["window_seconds"] == case["window_seconds"] == 30
        assert row["decision"] == "abstain" and row["root_cause_count"] == 0
        assert report["cleanup"]["volumes_preserved"] is True
        assert report["cleanup"]["preexisting_containers_unchanged"] is True
        assert not any(key in serialized for key in ('"record_id"', '"traceID"', '"order_id"', '"message"', '"root_causes"'))


def test_verified_insufficient_case_without_compose_report_is_rejected():
    catalog = generate_catalog()
    case = next(row for row in catalog["cases"] if row["class"] == "insufficient")
    case["compose_status"] = "verified"
    errors = validate_catalog(catalog)
    assert any("verified insufficient case requires compose_evidence_ref" in error for error in errors)


def test_four_variants_have_bounded_runtime_contracts_and_adapter():
    catalog = generate_catalog()
    variants = {case["case_id"]: case for case in catalog["cases"] if case["case_id"].startswith("op1-variant-")}
    expected = {
        "op1-variant-01": {"pool_hold_seconds": 6.0},
        "op1-variant-06": {"orders_version": "v3", "inventory_host": "inventory-v3"},
        "op1-variant-07": {"redis_failure_mode": "unresolved_host"},
        "op1-variant-08": {"payment_status": 429},
    }
    for case_id, parameters in expected.items():
        case = variants[case_id]
        assert case["injection"]["parameters"] == parameters
        assert case["executor"] == {"injector": case["injection"]["fault"], "adapter": "run-op1-case.ps1"}
        assert case["compose_status"] == "pending"

    root = __import__("pathlib").Path(__file__).resolve().parents[1]
    powershell = (root / "lab/run-op1-case.ps1").read_text(encoding="utf-8-sig")
    service = (root / "lab/service/app.py").read_text(encoding="utf-8")
    compose = (root / "lab/compose.yaml").read_text(encoding="utf-8")
    for contract in ("LAB_POOL_HOLD_SECONDS", "LAB_REDIS_FAILURE_MODE", "LAB_PAYMENT_REJECT_STATUS"):
        assert contract in powershell and contract in compose and contract in service
    assert '"inventory-v3"' in powershell and '"unresolved_host"' in powershell
    assert "payment_status" in powershell and "pool_hold_seconds" in powershell
    assert 'dependency_host="redis-unavailable"' in service
    assert 'dependency_host -eq "redis-unavailable"' in powershell


def test_newly_verified_variants_have_passed_public_evidence_and_unrun_stays_pending():
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    catalog = json.loads((root / "lab/scenarios/op1-case-catalog.json").read_text(encoding="utf-8"))
    by_id = {case["case_id"]: case for case in catalog["cases"]}
    for case_id in ("op1-variant-01", "op1-variant-06", "op1-variant-07", "op1-variant-08"):
        case = by_id[case_id]
        assert case["compose_status"] == "verified"
        evidence = json.loads((root / case["compose_evidence_ref"]).read_text(encoding="utf-8"))
        assert evidence["status"] == "passed" and evidence["case_id"] == case_id
        assert evidence["request"] == {"baseline_status": 200, "fault_status": 502, "recovery_status": 200}
    payment = json.loads((root / by_id["op1-variant-08"]["compose_evidence_ref"]).read_text(encoding="utf-8"))
    assert payment["fault_evidence"] == {
        "payment_http_status": 429, "payment_status_verified": True,
        "checkout_error_class": "http_error", "checkout_error_class_verified": True,
        "recovery_status": 200, "cleanup_verified": True,
    }
    assert by_id["op1-variant-08"]["compose_status"] == "verified"
    assert by_id["op1-variant-01"]["attempt_history"][0]["status"] == "failed"
    assert by_id["op1-variant-07"]["attempt_history"][0]["status"] == "failed"

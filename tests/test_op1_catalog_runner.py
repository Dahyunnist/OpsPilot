from copy import deepcopy
import json
from pathlib import Path
import subprocess

import pytest

import scripts.run_op1_catalog_case as runner_module
from scripts.run_op1_catalog_case import (classify_runner_failure, compose_project_name,
    create_private_telemetry_mount, execute_existing_case, plan_case, preflight_local_images,
    resolve_output, write_atomic)


ROOT = Path(__file__).resolve().parents[1]


def catalog_with_case():
    return {"cases": [{
        "case_id": "synthetic-case", "injection": {"fault": "slow_sql"},
        "compose_status": "pending",
    }]}


def test_unmapped_case_is_blocked_without_execution():
    result = plan_case(catalog_with_case(), "synthetic-case")
    assert result["status"] == "blocked"
    assert result["mode"] == "dry_run"
    assert result["failure_reason"] == "no_explicit_supported_injector_mapping"
    assert result["request"] is None and result["response"] is None
    assert result["cleanup"] == {"status": "not_started"}


def test_known_case_with_explicit_mapping_stays_pending_until_compose_replay():
    catalog = catalog_with_case()
    catalog["cases"][0]["executor"] = {"injector": "slow_sql"}
    result = plan_case(catalog, "synthetic-case")
    assert result["status"] == "blocked"
    assert result["failure_reason"] == "case_requires_compose_replay"


def test_pending_case_can_execute_only_through_explicit_adapter():
    catalog = catalog_with_case()
    catalog["cases"][0]["executor"] = {"injector": "slow_sql", "adapter": "run-op1-case.ps1"}
    result = plan_case(catalog, "synthetic-case", execute=True)
    assert result["status"] == "blocked"
    assert result["injector"] == "slow_sql"
    assert result["failure_reason"] == "execution_adapter_not_implemented"


def test_execution_cannot_claim_pass_before_adapter_exists_and_rejects_unknown_case():
    catalog = catalog_with_case()
    catalog["cases"][0].update(compose_status="verified", executor={"injector": "slow_sql"})
    result = plan_case(catalog, "synthetic-case", execute=True)
    assert result["status"] == "blocked"
    assert result["failure_reason"] == "execution_adapter_not_implemented"
    with pytest.raises(ValueError, match="unknown or duplicate"):
        plan_case(catalog, "not-in-catalog")


def test_output_path_rejects_traversal_and_atomic_writer_writes_complete_json(tmp_path):
    with pytest.raises(ValueError, match="inside repository"):
        resolve_output("../../outside.json")
    target = tmp_path / "result.json"
    write_atomic(target, {"status": "blocked", "request": None, "response": None})
    assert target.read_text(encoding="utf-8").endswith("}\n")
    assert list(tmp_path.iterdir()) == [target]


def test_local_image_preflight_only_inspects_and_never_pulls():
    calls = []

    class Result:
        returncode = 0

    def inspect(command, **kwargs):
        calls.append(command)
        return Result()

    assert preflight_local_images(inspect) == []
    assert len(calls) == 6
    assert all(command[:3] == ["docker", "image", "inspect"] for command in calls)
    assert all("pull" not in command for command in calls)


def test_runner_failure_is_classified_without_publishing_raw_diagnostics():
    assert classify_runner_failure("permission denied while opening npipe dockerDesktopLinuxEngine") == "docker_access_denied"
    assert classify_runner_failure("Required lab port 18081 is already in use") == "lab_port_conflict"
    assert classify_runner_failure("Redis host variant lacks a correlated resolver failure") == "fault_evidence_missing"


def test_compose_project_name_sanitizes_fault_and_uses_random_run_id():
    project = compose_project_name("db_pool_exhaustion", "d45f7174-ceec-470d-978f-b0812eb721b1")
    assert project == "opspilot-op1-db-pool-exhaustion-d45f7174ceec"
    assert "_" not in project


def test_private_telemetry_mount_never_points_at_shared_lab_file(tmp_path):
    output = tmp_path / "case.internal.json"
    directory, deployments, override = create_private_telemetry_mount(output)
    assert deployments.parent == directory
    assert deployments.read_text(encoding="utf-8") == ""
    rendered = override.read_text(encoding="utf-8")
    assert directory.resolve().as_posix() in rendered
    assert "target: /telemetry" in rendered
    assert "lab/telemetry" not in rendered.replace("\\", "/")
    with pytest.raises(FileExistsError):
        create_private_telemetry_mount(output)


def test_all_determinable_catalog_cases_use_only_reviewed_local_injectors(tmp_path, monkeypatch):
    catalog = json.loads((ROOT / "lab/scenarios/op1-case-catalog.json").read_text(encoding="utf-8"))
    cases = [item for item in catalog["cases"] if item.get("class") == "determinable"]
    calls = []
    monkeypatch.setattr(runner_module, "preflight_local_images", lambda: [])

    class Completed:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: calls.append((args, kwargs)) or Completed())
    for index, case in enumerate(cases):
        output = tmp_path / f"case-{index:02}.json"
        result = {"run_id": f"{index:08x}-0000-4000-8000-{index:012x}"}
        observed = execute_existing_case(case, result, output)
        assert observed["failure_reason"] is None
        assert observed["synthetic_only"] is True
        assert observed["gold_separation"] == "expected_labels_not_in_snapshot"

    assert len(calls) == 20
    assert all(args[3].endswith("run-op1-case-clean.ps1") for args, _ in calls)
    assert all(kwargs["env"]["OPSPILOT_PRIVATE_DEPLOYMENT_FILE"].endswith("deployments.jsonl")
        for _, kwargs in calls)
    assert len({kwargs["env"]["OP1_COMPOSE_PROJECT"] for _, kwargs in calls}) == 20


def test_unapproved_injector_is_blocked_without_launching_runner(tmp_path):
    case = {"injection": {"fault": "slow_sql"}}
    result = {"status": "planned", "run_id": "a-b", "request": None, "response": None}
    output = tmp_path / "result.json"
    assert execute_existing_case(case, result, output)["failure_reason"] == "no_reviewed_isolated_adapter"
    assert not output.exists()


def test_parameterized_case_passes_selected_scenario_to_reviewed_runner(tmp_path, monkeypatch):
    case = {"case_id": "op1-variant-03", "injection": {"fault": "slow_sql", "parameters": {"sql_delay_seconds": 2.0}},
            "executor": {"injector": "slow_sql", "adapter": "run-op1-case.ps1"}}
    result = {"status": "planned", "run_id": "a-b", "request": None, "response": None}
    output = tmp_path / "result.json"
    calls = []
    monkeypatch.setattr(runner_module, "preflight_local_images", lambda: [])

    class Completed:
        returncode = 1
        stdout = ""
        stderr = "synthetic runner stop"

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return Completed()

    monkeypatch.setattr(subprocess, "run", fake_run)
    observed = execute_existing_case(case, result, output)

    assert observed["failure_reason"] == "compose_runner_failed"
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert Path(args[args.index("-File") + 1]).name == "run-op1-case-clean.ps1"
    case_file = Path(args[args.index("-CaseFile") + 1])
    assert json.loads(case_file.read_text(encoding="utf-8"))["injection"] == case["injection"]
    assert kwargs["timeout"] == 240
    assert kwargs["encoding"] == "utf-8" and kwargs["errors"] == "replace"
    assert kwargs["env"]["OPSPILOT_COMPOSE_OVERRIDE"].endswith("compose.override.yaml")
    assert Path(kwargs["env"]["OPSPILOT_PRIVATE_DEPLOYMENT_FILE"]).read_text(encoding="utf-8") == ""
    scenario = json.loads(case_file.read_text(encoding="utf-8"))
    assert scenario["run_id"] == result["run_id"]
    assert 0 <= scenario["seed"] <= 0xFFFFFFFF


def test_bad_release_case_uses_reviewed_isolated_adapter(tmp_path, monkeypatch):
    case = {"case_id": "op1-base-03", "injection": {"service": "orders", "fault": "bad_release",
            "parameters": {"variant": "baseline"}}, "executor": {"injector": "bad_release", "adapter": "run-op1-case.ps1"}}
    result = {"status": "planned", "run_id": "a-b", "request": None, "response": None}
    output = tmp_path / "bad-release.json"
    calls = []
    monkeypatch.setattr(runner_module, "preflight_local_images", lambda: [])

    class Completed:
        returncode = 1
        stdout = ""
        stderr = "synthetic runner stop"

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return Completed()

    monkeypatch.setattr(subprocess, "run", fake_run)
    observed = execute_existing_case(case, result, output)
    assert observed["failure_reason"] == "compose_runner_failed"
    args, _ = calls[0]
    case_file = Path(args[args.index("-CaseFile") + 1])
    injection = json.loads(case_file.read_text(encoding="utf-8"))["injection"]
    assert injection["service"] == "orders"
    assert injection["parameters"] == {}

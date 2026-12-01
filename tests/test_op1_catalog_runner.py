from copy import deepcopy
from pathlib import Path

import pytest

from scripts.run_op1_catalog_case import execute_existing_case, plan_case, preflight_local_images, resolve_output, write_atomic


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


def test_unapproved_injector_is_blocked_without_launching_runner(tmp_path):
    case = {"injection": {"fault": "slow_sql"}}
    result = {"status": "planned", "run_id": "a-b", "request": None, "response": None}
    output = tmp_path / "result.json"
    assert execute_existing_case(case, result, output)["failure_reason"] == "no_reviewed_isolated_adapter"
    assert not output.exists()

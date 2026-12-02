from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_start_exec_and_stop_use_explicit_validated_compose_project():
    runner = (ROOT / "lab/run-op1-case.ps1").read_text(encoding="utf-8-sig")
    stop = (ROOT / "lab/stop.ps1").read_text(encoding="utf-8-sig")
    assert "OP1_COMPOSE_PROJECT" in runner and "OP1_COMPOSE_PROJECT" in stop
    assert "^opspilot-op1-[a-z0-9-]{8,48}$" in runner
    assert "^opspilot-op1-[a-z0-9-]{8,48}$" in stop
    assert runner.count("docker compose @composeArgs") >= 5
    assert "@(" in runner and '"-p", $projectName' in runner
    assert "docker compose @composeProjectArgs @composeFiles down" in stop
    assert "down -v" not in stop


def test_catalog_runner_sets_explicit_project_name_not_only_compose_environment():
    from scripts.run_op1_catalog_case import compose_project_name

    runner = (ROOT / "scripts/run_op1_catalog_case.py").read_text(encoding="utf-8")
    assert 'env["OP1_COMPOSE_PROJECT"] = project' in runner
    assert 'env["COMPOSE_PROJECT_NAME"] = project' in runner
    assert "project = compose_project_name(fault, result[\"run_id\"])" in runner
    assert compose_project_name("db_pool_exhaustion", "d45f7174-ceec-470d-978f-b0812eb721b1").startswith("opspilot-op1-db-pool-exhaustion-")

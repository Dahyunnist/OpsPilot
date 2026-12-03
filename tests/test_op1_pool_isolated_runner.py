from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_pool_runner_isolated_project_always_cleans_and_preserves_volumes():
    script_path = ROOT / "lab/run-op1-pool-exhaustion-isolated.ps1"
    assert script_path.is_file()
    script = script_path.read_text(encoding="utf-8-sig")
    assert "COMPOSE_PROJECT_NAME" in script and "[guid]::NewGuid()" in script
    assert "finally" in script
    assert "docker compose" in script and "down" in script
    assert "ps --all" in script
    assert 'catch {' in script and '$cleanupExit = 1' in script
    assert 'priorEnvironment' in script and 'SetEnvironmentVariable' in script
    assert "down -v" not in script and "volume rm" not in script


def test_pool_runner_emits_bounded_truth_free_evidence_on_failure():
    script_path = ROOT / "lab/run-op1-pool-exhaustion-isolated.ps1"
    assert script_path.is_file()
    script = script_path.read_text(encoding="utf-8-sig")
    for field in (
        "schema_version", "artifact_type", "synthetic_only", "baseline",
        "fault", "recovery", "evidence_record_counts", "cleanup", "status",
    ):
        assert field in script
    assert "run-op1-case.ps1" in script
    assert "injection-db-pool-exhaustion.json" in script
    injection_path = ROOT / "lab/scenarios/injection-db-pool-exhaustion.json"
    injection = injection_path.read_text(encoding="utf-8")
    assert '"oracle"' not in injection and '"root_causes"' not in injection
    assert "truth.json" not in script and "root_causes" not in script
    assert "root_causes" not in script
    assert "catch" in script and "failure_category" in script

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

import pytest

from opspilot import action_cli
from scripts.op4_synthetic_demo import DEFAULT_CASE_ID, ROOT, build_report, run_demo, validate_result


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


def test_wrong_human_confirmation_creates_no_ticket_and_only_temporary_state():
    with tempfile.TemporaryDirectory(dir=ROOT / ".tmp") as temp:
        test_root = Path(temp)
        defaults = action_cli.KEY_PATH, action_cli.APPROVAL_DIR, action_cli.AUDIT_PATH
        with patch("builtins.input", return_value="APPROVE wrong-case"), patch("sys.stdout"), patch("sys.stderr"):
            with pytest.raises(RuntimeError, match="approval rejected"):
                run_demo(test_root)
        run_dir = next(test_root.glob("op4-demo-*"))
        assert list((run_dir / "state" / "approvals").glob("*.json")) == []
        assert (run_dir / "state" / "approval.key").is_file()
        audit_path = run_dir / "state" / "audit.jsonl"
        assert not audit_path.exists() or audit_path.parent == run_dir / "state"
        assert action_cli.KEY_PATH == defaults[0]
        assert action_cli.APPROVAL_DIR == defaults[1]
        assert action_cli.AUDIT_PATH == defaults[2]


def test_correct_confirmation_dry_runs_only_inside_temporary_state():
    with tempfile.TemporaryDirectory(dir=ROOT / ".tmp") as temp:
        test_root = Path(temp)
        defaults = action_cli.KEY_PATH, action_cli.APPROVAL_DIR, action_cli.AUDIT_PATH

        expected_token = f"APPROVE {DEFAULT_CASE_ID}"

        def exact_confirmation(prompt: str) -> str:
            assert expected_token in prompt
            return expected_token

        with patch("builtins.input", side_effect=exact_confirmation), patch("sys.stdout"), patch("sys.stderr"):
            summary = run_demo(test_root, DEFAULT_CASE_ID)
        run_dir = Path(summary["artifacts_directory"])
        assert run_dir.parent == test_root
        report = json.loads((run_dir / "investigation.json").read_text(encoding="utf-8"))
        assert report["incident_id"] == DEFAULT_CASE_ID
        state = run_dir / "state"
        tickets = list((state / "approvals").glob("*.json"))
        assert len(tickets) == 1
        assert (state / "approval.key").is_file()
        events = [json.loads(line) for line in (state / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
        assert events[-1]["event_type"] == "dry_run_completed"
        assert events[-1]["case_id"] == report["incident_id"]
        assert summary["external_calls"] == summary["external_writes"] == 0
        assert summary["real_environment_verified"] is False
        assert action_cli.KEY_PATH == defaults[0]
        assert action_cli.APPROVAL_DIR == defaults[1]
        assert action_cli.AUDIT_PATH == defaults[2]


def test_demo_runner_never_mentions_or_uses_shared_var_paths():
    source = (ROOT / "scripts" / "op4_synthetic_demo.py").read_text(encoding="utf-8")
    launcher = (ROOT / "scripts" / "run_op4_synthetic_demo.ps1").read_text(encoding="utf-8")
    assert "var/action-approvals" not in source + launcher
    assert "var/action-audit.jsonl" not in source + launcher
    assert "--output-root" in launcher
    assert "--case-id $CaseId" in launcher
    assert "op4-demo-retest-01" in launcher


def test_demo_rejects_unsafe_case_id_before_creating_run_state():
    with tempfile.TemporaryDirectory(dir=ROOT / ".tmp") as temp:
        with pytest.raises(ValueError, match="case ID"):
            run_demo(Path(temp), "../shared-var")
        assert list(Path(temp).iterdir()) == []


def test_powershell_launcher_imports_opspilot_from_outside_repository():
    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if powershell is None:
        pytest.skip("PowerShell is unavailable")
    launcher = ROOT / "scripts" / "run_op4_synthetic_demo.ps1"
    python_exe = sys.executable.replace("'", "''")
    with tempfile.TemporaryDirectory() as temp:
        probe = Path(temp) / "python-probe.ps1"
        probe.write_text(
            f"& '{python_exe}' -c \"import opspilot; print('opspilot-import-ok')\"\n"
            "exit $LASTEXITCODE\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(launcher),
                "-Python", str(probe)],
            cwd=temp,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
    assert result.returncode == 0, result.stderr
    assert "opspilot-import-ok" in result.stdout

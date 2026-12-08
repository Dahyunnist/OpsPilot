from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]


def test_retry_storm_uses_one_fault_order_and_requires_three_failed_attempts():
    runner = (ROOT / "lab/run-op1-case.ps1").read_text(encoding="utf-8-sig")
    app = (ROOT / "lab/service/app.py").read_text(encoding="utf-8")
    case = (ROOT / "lab/scenarios/vertical-retry-storm.json").read_text(encoding="utf-8")
    assert '"retry_storm"' in runner
    assert '$faultId = [guid]::NewGuid().ToString()' in runner
    assert 'Body (@{order_id=$faultId}|ConvertTo-Json)' in runner
    assert '$failedAttempts.Count -lt $expectedFailures' in runner
    assert '$_.raw.message -eq "payment attempt failed"' in runner
    assert '$_.raw.order_id -eq $faultId' in runner
    assert re.search(
        r'\$fault -notin\s+@\("bad_release",\s*"retry_storm"(?:,\s*"[^"]+")*\)\s*-and',
        runner,
    )
    assert 'RETRY_FAILURE_COUNT + 1 if FAULT == "retry_storm" else 1' in app
    assert 'PAYMENT_FAILURES_REMAINING = RETRY_FAILURE_COUNT' in app
    assert '"payment attempt failed"' in runner
    assert '"retry_amplification"' in case


def test_retry_storm_recovery_runs_after_fault_snapshot_and_cleanup_keeps_volumes():
    runner = (ROOT / "lab/run-op1-case.ps1").read_text(encoding="utf-8-sig")
    wrapper = (ROOT / "lab/run-op1-case-clean.ps1").read_text(encoding="utf-8-sig")
    evidence_check = runner.index('if ($fault -eq "retry_storm")')
    recovery_reset = runner.rindex('$env:LAB_FAULT = "none"')
    assert runner.index('capture_lab_snapshot.py') < evidence_check < recovery_reset
    assert 'order_id=$recoveryId' in runner
    assert 'finally' in wrapper and 'stop.ps1' in wrapper
    assert '-v' not in (ROOT / "lab/stop.ps1").read_text(encoding="utf-8-sig")

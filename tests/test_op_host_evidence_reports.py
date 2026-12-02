import json
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
SLOW_SQL_REPORT = ROOT / "reports/op1-slow-sql-recheck-2b82dfd9d35349e7b4c33d76bd0c741a.json"
INSUFFICIENT_REPORT = ROOT / "reports/op2-insufficient-compose-host-a3c83ec6705e44bbb88b325121148bbf.json"


def _load_public_host_report(path: Path) -> tuple[dict, str]:
    raw = path.read_text(encoding="utf-8-sig")
    lower = raw.lower()
    assert not re.search(r"[A-Z]:\\\\Users\\\\", raw, re.IGNORECASE)
    assert not re.search(r"(?:api-cost-ledger|provider-billing|\.csv|account[_ -]?(?:balance|alias))", lower)
    assert not re.search(r"(?:api[_-]?key|authorization)\s*[:=]\s*[^\s,}\"]+", lower)
    assert not re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", raw)
    return json.loads(raw), raw


def test_slow_sql_fault_recovery_and_telemetry_host_report_contract():
    report, raw = _load_public_host_report(SLOW_SQL_REPORT)
    assert report["acceptance"] == {
        "slow_request_succeeded": True,
        "recovery_succeeded": True,
        "telemetry_evidence_complete": True,
        "status": "passed",
    }
    timeline = report["timeline"]
    assert [timeline[key] for key in (
        "baseline_response_status", "fault_response_status", "recovery_response_status"
    )] == [200, 200, 200]
    assert timeline["fault_request_duration_ms"] == 1586.8
    assert timeline["recovery_request_duration_ms"] == 43.7
    assert report["evidence"]["correlated"] is True
    assert len(report["evidence"]["traces"]) == 10
    assert len(report["evidence"]["logs"]) == 1
    assert report["cleanup"]["containers_empty"] is True
    assert report["cleanup"]["volumes_deleted"] is False
    assert "raw_jaeger_response" in raw


def test_six_insufficient_compose_report_records_all_abstentions_and_safe_cleanup():
    report, _raw = _load_public_host_report(INSUFFICIENT_REPORT)
    assert report["status"] == "passed"
    assert report["model_calls"] == 0
    assert report["coverage"] == {
        "case_count": 6,
        "passed_count": 6,
        "pending_count": 0,
        "model_matrix_snapshots_created": 0,
        "compose_cases_verified": True,
    }
    assert all(row["decision"] == "abstain" and row["root_cause_count"] == 0
        and row["window_seconds"] == 30 for row in report["cases"])
    assert report["cleanup"] == {
        "attempted": True,
        "project_containers_removed": True,
        "project_networks_removed": True,
        "volumes_preserved": True,
        "preexisting_containers_unchanged": True,
    }

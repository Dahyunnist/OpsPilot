from pathlib import Path

import pytest

from scripts.run_op1_insufficient_compose import (
    COMPOSE,
    EXPECTED_INVESTIGATOR_SOURCE_STATUS,
    EXPECTED_SOURCE,
    _verify_outcome,
    compose_base,
    compose_down_command,
    project_resource_command,
)


ROOT = Path(__file__).resolve().parents[1]


def test_every_insufficient_case_requires_source_signal_and_real_investigator_abstention():
    for fault, (source, expected_status) in EXPECTED_SOURCE.items():
        outcome = {
            "status": "passed",
            "window_seconds": 30,
            "source_status": "error" if expected_status == "error" else expected_status,
            "evidence": {},
            "investigation": {
                "decision": "abstain",
                "root_cause_count": 0,
                "evidence_reference_count": 0,
                "source_status": {source: EXPECTED_INVESTIGATOR_SOURCE_STATUS[fault]},
            },
        }
        if fault == "trace_export_delay":
            outcome["evidence"] = {"initial_record_count": 0, "recovered": True}
        elif fault == "logs_truncated":
            outcome["source_status"] = "truncated"
            outcome["evidence"] = {"truncated": True, "limit": 1}
        elif fault == "orphan_trace":
            outcome["source_status"] = "orphaned"
            outcome["evidence"] = {"order_correlation": False, "decision": "abstain"}
        passed, summary = _verify_outcome(fault, outcome)
        assert passed, fault
        assert summary["decision"] == "abstain"
        outcome["investigation"]["root_cause_count"] = 1
        assert not _verify_outcome(fault, outcome)[0], fault


def test_compose_invocations_require_generated_explicit_project():
    args = compose_base("op2-insuff-012345abcdef")
    assert args[:3] == ["docker", "compose", "-p"]
    assert args[3] == "op2-insuff-012345abcdef"
    assert args[4:6] == ["-f", str(COMPOSE)]
    down = compose_down_command("op2-insuff-012345abcdef")
    assert down[-4:] == ["down", "--remove-orphans", "--timeout", "10"]
    assert "--volumes" not in down
    with pytest.raises(ValueError):
        compose_base("opspilot-lab")


def test_project_cleanup_queries_are_exactly_scoped_by_compose_label():
    project = "op2-insuff-012345abcdef"
    assert project_resource_command("ps", project) == [
        "docker", "ps", "--all", "--quiet", "--filter", f"label=com.docker.compose.project={project}"
    ]
    assert project_resource_command("network", project) == [
        "docker", "network", "ls", "--quiet", "--filter", f"label=com.docker.compose.project={project}"
    ]
    with pytest.raises(ValueError):
        project_resource_command("volume", project)


def test_compose_source_is_local_image_loopback_only_and_read_only_mounted():
    content = COMPOSE.read_text(encoding="utf-8")
    service = (ROOT / "lab/source_fault_service.py").read_text(encoding="utf-8")
    assert "image: python:3.12-slim" in content
    assert 'published: "0"' in content
    assert "host_ip: 127.0.0.1" in content
    assert "read_only: true" in content
    assert "ports:\n      - \"127.0.0.1:" not in content
    assert '"logs_unavailable"' in service and '_respond(self, 503' in service

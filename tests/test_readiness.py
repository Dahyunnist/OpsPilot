import json
from opspilot.review_cli import main


def test_actual_budget(capsys):
    main(["--demo","--strategy","auto"])
    r=json.loads(capsys.readouterr().out)["result"]
    assert r["budget"]["reads"] == 4
    assert r["budget"]["calls"] == 4
    assert r["sources"]["deployments"] == "empty"
    assert r["pending"] == [] and not r["counterevidence"]


def test_denied_cached_source():
    from opspilot.inquiry import Session
    from scripts.inquiry_calibration import CONFIG, fixture, Script
    from opspilot.sources import Snapshot
    i,rows=fixture("ambt")
    s=Session(Snapshot(rows),CONFIG,i)
    s.read("metrics")
    r=s.run(Script(),initial=["metrics"],domain=["logs"])
    assert r.status == "degraded" and not r.calls and not r.observations


def test_paired_plan():
    from scripts.readiness_trial import Workload
    plan = Workload.freeze("fake")
    assert len(plan["payloads"]) == 57
    assert len(set(plan["inputs"])) == 8
    assert plan["per_arm_limit"] == 4
    assert not set(plan["payloads"]) & set(Workload.freeze("other")["payloads"])


def test_host_record():
    from pathlib import Path
    root=Path("reports/resume-readiness")
    for file,expected in [("redis",2),("redis-recheck",2),("redis-final",4)]:
        report=json.loads((root/(file+".json")).read_text())
        assert report["clean"] and all(c["recovery"] for c in report["cases"])
        assert sum(c["match"] for c in report["cases"])==expected
    assert report["cases"][-1]["status"]=="abstain"
    assert len(report["cases"][2]["predictions"])==2

def test_paid_artifacts():
    from pathlib import Path
    root = Path("reports/resume-readiness")
    for name,total,hits in [("paid",39,[7,3,1,1,5]),("retest",43,[7,6,6,6,7])]:
        d=json.loads((root/(name+".json")).read_text())
        rows=d["rows"]
        assert d["attempts"]==d["completed"]==total==sum(r["provider_requests"] for r in rows)
        assert len({(r["input_sha"],r["arm"]) for r in rows})==len(rows)==40
        assert all(r["queries"]<=3 and r["model_steps"]<=4 for r in rows)
        assert [sum(r["exact"] for r in rows if r["arm"]==a)
                for a in ("rules","fixed","single","multi","auto")]==hits
        assert not any(set(r)&{"prompt","reply","messages","user","raw"} for r in rows)

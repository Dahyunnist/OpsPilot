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

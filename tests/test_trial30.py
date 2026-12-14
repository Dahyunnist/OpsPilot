import json
from pathlib import Path
from scripts.trial30 import corpus, digest, investigate, profile, Snapshot
from scripts.score_trial30 import EXPECTED
from opspilot.attribution import reconcile


def test_frozen_and_decidable():
    cases = corpus()
    assert len({digest(row[1:]) for row in cases}) == 30
    assert [digest(row) for row in cases] == json.loads(Path("profiles/trial30.sha256.json").read_text())
    config = profile("profiles/trial30.json")
    for (_, start, end, records), label in zip(cases, EXPECTED, strict=True):
        result = investigate(Snapshot(records), config, "orders", start, end)
        assert "error" not in result
        assert set(result["confirmed"]) == {"orders/"+cause for cause in label.split()}


def test_independent_corroboration_requires_specific_signal():
    config = profile("profiles/lab.json")
    cause = "orders/slow_sql"
    facts = {"span":dict(source="traces",service="orders",
                         attributes=dict(operation="postgres.query",duration_ms=1500)),
             "duration":dict(source="metrics",service="orders",
                             attributes=dict(name="opspilot_http_duration_ms_sum",delta=1500))}
    def check(refs):
        return reconcile(config, facts, [{cause:refs}])["confirmed"]
    assert check(["span"])[cause] == ["duration","span"]
    assert not check(["duration"])
    assert not check(["span","unknown"])
    del facts["duration"]
    assert not check(["span"])

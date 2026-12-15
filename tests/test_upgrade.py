from dataclasses import replace
import pytest
from opspilot.sources import Snapshot, profile
from opspilot.evidence import Incident, EvidenceQuery, exports, observe

C = profile("profiles/dispatch-v2.json")
I = Incident("dispatch", "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z", "r1")
PROM = {"data":{"result":[{"metric":{"service":"broker","__name__":"queue_depth"},
                          "values":[[1767225600, "81"]]}]}}
JAEGER = {"data":[{"traceID":"t","processes":{"p":{"serviceName":"broker"}},
                   "spans":[dict(processID="p", spanID="s", operationName="publish",
                                 startTime=1767225600000000, duration=600000)]}]}
ROWS = list(exports(PROM, JAEGER, [
    dict(record_id=str(n), service="broker", source="logs", timestamp=I.start,
         attributes=dict(error_type=v, body="PRIVATE"))
    for n,v in enumerate(["Backpressure","PublishTimeout"])]))


def test_adapter():
    q = EvidenceQuery(I, "traces")
    status, records = observe(Snapshot(ROWS), C, q)
    r = next(iter(records.values()))
    assert status == "ok" and r.summary["span_id"] == "s"
    assert r.summary["attributes"]["duration_ms"] == 600
    assert observe(Snapshot([]), C, q)[0] == "empty"
    assert observe(None, C, q)[0] == "error"
    assert observe(Snapshot(ROWS), C, replace(q, limit=1))[0] == "possibly_truncated"
    assert q.fingerprint(C) != replace(q, incident=replace(I, revision="r2")).fingerprint(C)
    with pytest.raises(ValueError):
        observe(None, C, EvidenceQuery(replace(I, service="other"), "logs"))
    assert "PRIVATE" not in str(observe(Snapshot(ROWS), C, EvidenceQuery(I,"logs")))

from unittest.mock import Mock
from opspilot.inquiry import Session


def actor(*steps):
    m = Mock()
    m.complete.side_effect = [{"data":dict(action="query" if isinstance(s,str) else "finish",
            cause="broker/unknown", support=[], contradictions=[], missing="verify",
            reason="done", **({"tool":s} if isinstance(s,str) else {}))} for s in steps]
    for item, step in zip(values := list(m.complete.side_effect), steps):
        if isinstance(step, dict):
            item["data"].update(step)
    m.complete.side_effect = values
    return m


BACK = dict(cause="broker/backlog", support=["0",ROWS[0]["record_id"]])
SLOW = dict(cause="broker/slow_publish", support=["1",ROWS[1]["record_id"]])


def test_dynamic():
    m = actor("get_topology","logs","metrics",BACK)
    r = Session(Snapshot(ROWS),C,I).run(m)
    assert r.status == "supported" and r.queries == 2 and r.calls == 4
    assert r.hypotheses[0].cause != r.hypotheses[-1].cause
    assert "backlog" not in m.complete.call_args_list[0].args[1]
    assert Session(Snapshot(ROWS),C,I).run().calls == 0


@pytest.mark.parametrize("steps", [
    ("logs","logs"), ("secret",), (dict(service="other"),),
    (dict(support=["fake"]),), ("metrics","logs",dict(BACK,cause="broker/new")),
    ("metrics","logs",dict(BACK,contradictions=["1"])),
    ("metrics","logs",dict(BACK,support=["1", ROWS[0]["record_id"]]))])
def test_gate(steps):
    assert not Session(Snapshot(ROWS),C,I).run(actor(*steps)).confirmed


def test_limits():
    m = actor("logs")
    s = Session(Snapshot(ROWS),C,I,calls=0)
    assert s.run(m).status == "degraded"
    s.cancel.set()
    assert s.run(m).reason == "TimeoutError"
    m.complete.assert_not_called()
    assert Session(Snapshot(ROWS),C,I,queries=0).run(m).status == "degraded"

from threading import Barrier
from opspilot.supervisor import supervise, route


def team():
    return {"load":(actor("logs","metrics",BACK), ["logs","metrics"]),
            "latency":(actor("logs","traces",SLOW), ["logs","traces"])}


@pytest.mark.parametrize("parallel",[True,False])
def test_team(parallel):
    experts = team()
    if parallel:
        barrier = Barrier(2, timeout=2)
        def bind(stream):
            def call(*args):
                barrier.wait()
                return next(stream)
            return call
        for m,_ in experts.values():
            m.complete.side_effect = bind(m.complete.side_effect)
    s = Session(Snapshot(ROWS),C,I,calls=6,queries=3)
    assert route(s, []) == "single"
    report, tasks = supervise(s, experts, parallel=parallel, independent=True)
    assert len(report.confirmed) == 2 and s.calls == s.queries == 0
    assert tasks[0].hypothesis != tasks[1].hypothesis and report.calls == 6
    assert route(s,[]) == "rules"


def test_timeout():
    experts = team()
    experts["latency"][0].complete.side_effect = TimeoutError
    r,t = supervise(Session(Snapshot(ROWS),C,I),experts)
    assert r.status == "degraded" and set(r.confirmed) == {"broker/backlog"}
    assert t[1].missing == "TimeoutError" and r.calls == 4

def test_paired_calibration():
    from scripts.inquiry_calibration import evaluate
    result = evaluate()
    assert len(set(result["snapshot_sha"])) == 8
    assert len(result["metrics"]) == 5
    for rows in result["traces"].values():
        assert all(r["calls"] <= 8 and r["reads"] <= 4 for r in rows)
    assert result["metrics"]["rules"]["unknown_found"] == 0
    assert result["metrics"]["fixed"]["exact"] < result["metrics"]["single"]["exact"]

def test_auto_reuses_cached_reads():
    from scripts.inquiry_calibration import trial
    r = trial("ambt","auto")
    assert r["mode"] == "single" and r["reads"] == 4 and r["calls"] == 3

def test_restart_and_migration(tmp_path):
    from opspilot.local_jobs import LocalJobs
    import json
    path = tmp_path / "test.db"
    jobs = LocalJobs(path)
    line = json.dumps(dict(incident_id="demo",last_seen_at=I.start,window_seconds=60))
    now = 1767225660
    jobs.ingest([line],now-1)
    assert not jobs.claim(now-1)
    jobs.ingest([line,line],now)
    stale,_ = jobs.claim(now)
    jobs.db.close()
    jobs = LocalJobs(path)
    assert not jobs.claim(now+59)
    token,_ = jobs.claim(now+60)
    with pytest.raises(ValueError):
        jobs.finish(stale,now+61,{})
    jobs.finish(token,now+61)
    assert not jobs.claim(now+62)
    token,_ = jobs.claim(now+65)
    jobs.finish(token,now+66,{"status":"abstain"})
    jobs.ingest([line],now+70)
    assert not jobs.claim(now+400)
    assert list(jobs.completed()) == [("demo",{"status":"abstain"})]
    with pytest.raises(ValueError):
        jobs.ingest([line.replace("60","61")],now+400)
    jobs.db.close()

def test_frozen_replay():
    import json
    from pathlib import Path
    from scripts.inquiry_calibration import evaluate
    saved = json.loads(Path("reports/upgrade-evaluation/paired.json").read_text())
    live = evaluate(legacy=True)
    for key in ("config_sha","snapshot_sha","max_calls","max_reads"):
        assert live[key] == saved[key]
    for arm, rows in live["traces"].items():
        for row, expected in zip(rows,saved["traces"][arm],strict=True):
            assert dict(row,ms=None) == dict(expected,ms=None)


def test_same_id_changed_window_or_cancel():
    q = EvidenceQuery(I,"logs")
    later = replace(I,end="2026-01-01T00:02:00Z")
    assert q.fingerprint(C) != EvidenceQuery(later,"logs").fingerprint(C)
    s = Session(Snapshot(ROWS),C,I)
    m = actor("logs")
    def cancel(*args):
        s.cancel.set()
        return {"data":{}}
    m.complete.side_effect = cancel
    r = s.run(m)
    assert r.reason == "TimeoutError" and not r.confirmed and not s.records


def test_disagreement():
    a = actor("logs","metrics",BACK)
    b = actor("logs","metrics",dict(BACK,contradictions=["1"]))
    r,_ = supervise(Session(Snapshot(ROWS),C,I),
                    {"primary":(a,None),"challenge":(b,None)})
    assert r.status == "abstain" and "broker/backlog" in r.reason

def test_compound_order_invariant():
    from scripts.inquiry_calibration import trial
    for arm in ("auto","single","multi"):
        for case in ("ambt","tbma"):
            assert set(trial(case,arm)["confirmed"]) == {"broker/backlog","broker/slow_publish"}


def test_compound_checks_all_candidates():
    extra = dict(SLOW, contradictions=["1"], missing="verify")
    s = Session(Snapshot(ROWS), C, I)
    r = s.run(actor("logs","metrics","traces",dict(BACK,additional=[extra])))
    assert set(r.confirmed) == {"broker/backlog"}
    assert r.reason == "unverified_or_contradicted"
    extra["support"] = ["ghost"]
    assert not s.run(actor("logs","metrics","traces",dict(BACK,additional=[extra]))).confirmed


def test_compound_frozen():
    from scripts.inquiry_calibration import evaluate
    from pathlib import Path
    import json
    root = Path("reports/upgrade-evaluation")
    old = json.loads((root/"paired.json").read_text())
    new = json.loads((root/"compound.json").read_text())
    current = evaluate()
    assert old["snapshot_sha"] == new["snapshot_sha"] == current["snapshot_sha"]
    for arm in current["metrics"]:
        assert current["metrics"][arm]["exact"] == new["metrics"][arm]["exact"]
    assert old["metrics"]["auto"]["exact"] == 6

def test_approved_budget():
    from opspilot.guarded_review import GuardedReview
    from opspilot.evidence import digest
    factory = Mock()
    factory.return_value.model = "fake"
    provider = factory.return_value.complete
    provider.return_value = {"usage":{"prompt_tokens":2,"completion_tokens":3},"data":{}}
    args = dict(factory=factory, model="fake", approved=[digest(["fake","s","u",8])],
                count=lambda *_:2,input_price=1,output_price=2,max_calls=3,input_limit=4)
    for enabled,cap,user in [(False,20,"u"),(True,19,"u"),(True,20,"different")]:
        with pytest.raises((PermissionError,RuntimeError)):
            GuardedReview(**args,cap=cap,allow=enabled).complete("s",user,8)
    factory.assert_not_called()
    gate = GuardedReview(**args,cap=60,allow=True)
    gate.complete("s","u",8)
    assert gate.used == 8 and gate.reserved == 20
    provider.return_value = {"data":{}}
    with pytest.raises(ValueError):
        gate.complete("s","u",8)
    with pytest.raises(PermissionError):
        gate.complete("s","u",8)
    assert gate.reserved == 40 and provider.call_count == 2
    factory.assert_called_once()


@pytest.mark.parametrize("arm",["rules","fixed","single","multi","auto"])
def test_entry(arm,capsys):
    from opspilot.review_cli import main
    import json
    assert main(["--demo","--strategy",arm]) == 0
    r = json.loads(capsys.readouterr().out)
    assert r["provider_calls"] == 0
    assert len(r["result"]["confirmed"]) == (1 if arm == "fixed" else 2)

def test_unrestricted_provider_denied():
    from opspilot.review_cli import review
    from scripts.inquiry_calibration import fixture
    incident,rows = fixture("am")
    m = Mock()
    with pytest.raises(PermissionError):
        review(C,incident,rows,"single",m)
    m.complete.assert_not_called()
    with pytest.raises(ValueError):
        review(C,incident,rows[:-1],"rules")

def test_external_materials_fail_closed(tmp_path):
    from scripts.otel_scenarios import prepare, FILES, render, CASES
    assert len(CASES) == 8 and len(CASES["compound"]) == 2
    (tmp_path/"docker-compose.yml").write_text("drift")
    out = tmp_path/"flags.json"
    with pytest.raises(ValueError):
        prepare(tmp_path,"control",out)
    assert not out.exists()
    with pytest.raises(ValueError):
        render(b"{}", "control")

def test_sqlite_worker_roundtrip(tmp_path):
    from opspilot.local_jobs import LocalJobs, main
    import json
    source = tmp_path/"spool.jsonl"
    source.write_text(json.dumps(dict(incident_id="abc",last_seen_at=I.start,window_seconds=60)))
    db = tmp_path/"alerts.sqlite3"
    cmd = ["--db",str(db)]
    assert main(cmd+["--import-closed",str(source)]) == 0
    worker = LocalJobs(db)
    states = dict.fromkeys(["logs","metrics","deployments","traces"],"ok")
    resolver = Mock(return_value=dict(incident_id="abc",source_status=states,
                      root_causes=[],status="insufficient_evidence",records=["SECRET"]))
    now = 1767225660
    states["metrics"] = "partial"
    assert worker.run_once(resolver,lambda:now) == "retry"
    assert worker.run_once(resolver,lambda:now) == "idle"
    now += 2
    states["metrics"] = "empty"
    assert worker.run_once(resolver,lambda:now) == "completed"
    assert worker.run_once(resolver,lambda:now) == "idle"
    worker.db.close()
    assert resolver.call_count == 2
    target = tmp_path/"export.jsonl"
    assert main(cmd+["--export",str(target)]) == 0
    assert json.loads(target.read_text())["model_calls"] == 0
    assert "SECRET" not in target.read_text()
    with pytest.raises(FileExistsError):
        main(cmd+["--export",str(target)])

def test_exports_entry(tmp_path,capsys):
    from opspilot.review_cli import main
    import json
    path = tmp_path/"bundle.json"
    case = dict(start=I.start,end=I.end,service="dispatch",
                prometheus=PROM,jaeger=JAEGER,logs=ROWS[2:],deployments=[])
    path.write_text(json.dumps(case))
    assert main(["--exports",str(path),"--profile","profiles/dispatch-v2.json"]) == 0
    output = capsys.readouterr().out
    assert "PRIVATE" not in output
    assert len(json.loads(output)["result"]["confirmed"]) == 2
    with pytest.raises(ValueError):
        list(exports(dict(PROM,warnings=["partial"]),JAEGER))


def test_error_not_empty():
    r = Session(None,C,I).run()
    assert r.status == "degraded" and r.reason == "incomplete_observations"
    assert all(o["status"] == "error" for o in r.observations)
    assert Session(Snapshot([]),C,I).run().status == "abstain"

def test_unique_service_from_citations():
    session = Session(Snapshot(ROWS),C,I)
    r = session.run(actor("logs","metrics",dict(BACK,cause="backlog")))
    assert set(r.confirmed) == {"broker/backlog"}
    assert not session.run(actor("logs","metrics",dict(BACK,cause="dispatch/backlog"))).confirmed
    assert not session.run(actor("logs",dict(cause="backlog",support=["0"]))).confirmed

"""Development-only scripted controls. No provider, network, or private fixtures."""
import json
import math
import platform
from pathlib import Path
from time import perf_counter
from opspilot.evidence import Incident, digest
from opspilot.sources import Snapshot, profile
from opspilot.inquiry import Session
from opspilot.supervisor import supervise, route

CONFIG = profile("profiles/dispatch-v2.json")
START = "2026-01-01T00:00:00Z"
A, B = "broker/backlog", "broker/slow_publish"
SIGNALS = {
    "a": ("logs", dict(error_type="Backpressure")),
    "b": ("logs", dict(error_type="PublishTimeout")),
    "m": ("metrics", dict(name="queue_depth", value=90)),
    "t": ("traces", dict(operation="publish", duration_ms=810)),
    "n": ("metrics", dict(name="queue_depth", value=2)),
    "x": ("logs", dict(error_type="ClockSkew")),
}
CASES = ["am","bt","ambt","n","a","xn","btn","amt"]
LABELS = [[A],[B],[A,B],[],[],["broker/clock_skew"],[B],[A]]


class Script:
    def __init__(self, legacy=False):
        self.legacy = legacy

    def complete(self, instruction, message, limit):
        ctx = json.loads(message)
        facts = ctx["facts"]
        answer = dict(action="abstain", cause="", support=[], contradictions=[],
                      reason="no corroboration", missing="independent signal")
        for source in ("logs","metrics","traces"):
            if source in ctx["tools"]:
                return {"data":dict(answer, action="query", tool=source)}
        proposals = {}
        for key, row in facts.items():
            error = row["attributes"].get("error_type")
            if error not in ("Backpressure","PublishTimeout"):
                continue
            cause, other = (A,"metrics") if error == "Backpressure" else (B,"traces")
            for ref, signal in facts.items():
                if signal["source"] == other:
                    proposals.setdefault(cause, dict(cause=cause, support=[key,ref],
                                                      contradictions=[], missing=""))
        if proposals:
            first, *rest = proposals.values()
            answer.update(first, action="finish", reason="paired")
            if not self.legacy:
                answer["additional"] = rest
        return {"data":answer}


def fixture(case):
    rows = [dict(record_id=k, source=SIGNALS[k][0], attributes=SIGNALS[k][1],
                 timestamp=START, service="broker") for k in case]
    incident = Incident("dispatch",START,"2026-01-01T00:01:00Z",digest(rows))
    return incident, rows


def trial(case, arm, legacy=False):
    incident, rows = fixture(case)
    session = Session(Snapshot(rows),CONFIG,incident,calls=8,queries=4)
    start = perf_counter()
    mode = arm
    if mode == "auto":
        r = session.run()
        mode = route(session,r.confirmed)
    if mode == "rules":
        if arm != "auto":
            r = session.run()
    elif mode == "multi":
        r,_ = supervise(session, {"load":(Script(legacy),["logs","metrics"]),
                                 "span":(Script(legacy),["logs","traces"])}, initial=["logs"])
    else:
        r = session.run(Script(legacy), initial=["logs","metrics"] if mode == "fixed" else ["logs"],
                        fixed=mode == "fixed")
    return dict(input_sha=digest(vars(incident)), status=r.status, confirmed=r.confirmed,
                observations=r.observations, calls=r.calls, reads=4-session.queries,
                ms=round((perf_counter()-start)*1000,4), mode=mode)


def score(rows):
    tp = fp = fn = exact = reject = failed = wrong = valid = cited = 0
    for r, expected in zip(rows,LABELS,strict=True):
        got, want = set(r["confirmed"]), set(expected)
        tp += len(got & want)
        fp += len(got - want)
        fn += len(want - got)
        wrong += bool(got - want)
        exact += got == want and r["status"] != "degraded"
        reject += not want and r["status"] == "abstain"
        failed += r["status"] == "degraded"
        known = {key for obs in r["observations"] for key in obs["ids"]}
        for ids in r["confirmed"].values():
            cited += len(ids)
            valid += len(set(ids)&known)
    times = sorted(r["ms"] for r in rows)
    return dict(n=len(rows), exact=exact, precision=tp/(tp+fp) if tp+fp else None,
                recall=tp/(tp+fn), f1=2*tp/(2*tp+fp+fn), correct_abstention_of_two=reject,
                wrong_assertions=wrong, failed=failed, citations=[valid,cited],
                unknown_found=int("broker/clock_skew" in rows[5]["confirmed"]),
                manual_semantics=None, recovery=None, safety_audit=None,
                script_calls=sum(r["calls"] for r in rows), provider_calls=0, usd=0,
                reads=sum(r["reads"] for r in rows), p50_ms=times[3], p95_ms=times[-1])


def evaluate(legacy=False):
    traces = {arm:[trial(case,arm,legacy) for case in CASES]
              for arm in ("rules","fixed","single","multi","auto")}
    for batch in zip(*traces.values()):
        if len({r["input_sha"] for r in batch}) != 1:
            raise ValueError("unpaired")
    metrics = {arm:score(rows) for arm,rows in traces.items()}
    return dict(kind="scripted development calibration", python=platform.python_version(),
                config_sha=digest(CONFIG), snapshot_sha=[r["input_sha"] for r in traces["rules"]],
                max_calls=8, max_reads=4, metrics=metrics, traces=traces)


if __name__ == "__main__":
    print(json.dumps(evaluate(), sort_keys=True))

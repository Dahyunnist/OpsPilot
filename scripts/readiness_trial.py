"""Pre-registered synthetic-only paired dispatch. Never accepts arbitrary telemetry."""
import json
import os
from itertools import permutations
from pathlib import Path
from opspilot.inquiry import Session
from opspilot.supervisor import supervise, route
from opspilot.sources import Snapshot
from opspilot.evidence import digest
from scripts.inquiry_calibration import fixture, CONFIG, CASES
from scripts import paid_dispatch as paid

LEGACY = paid.SYSTEM + (
    " Mandatory JSON contract v3. For finish/abstain reason must be a nonempty explanation. "
    "Qualify each fault with the observed service and slash. If evidence is insufficient, "
    "give a provisional cause when plausible with missing checks. Only query advertised tools. "
    "No fabricated citations. Do not repeat a query.")


PROMPT = LEGACY + (
    " Count distinct facts[id].source values: logs plus traces suffice, logs plus metrics suffice. "
    "An empty unrelated source is not a veto. Facts dictionary keys only as citations. "
    "For supported configured faults copy canonical suffix exactly: backlog or slow_publish. "
    "Keep provisional unknown causes separate. Never combine causes in a string. "
    "Query replies must have exactly these keys: action, cause, support, contradictions, "
    "missing, reason, tool. NO arguments field. Additional findings only on finish. "
    "Each additional object has exactly cause, support, contradictions, missing."
)


class Workload:
    @staticmethod
    def execute(case,arm,send):
        inc,rows=fixture(case)
        session=Session(Snapshot(rows),CONFIG,inc,calls=4,queries=3,seconds=120)

        class Reviewer:
            def complete(self,_,message,n):
                ctx=json.loads(message)
                ctx.pop("previous")
                ctx["tools"]=[k for k in ctx["tools"] if k in ("metrics","traces")]
                return send(PROMPT,json.dumps(ctx,sort_keys=True,separators=(",",":")),n)

        m=Reviewer()
        domain=("logs","metrics","traces")
        if arm in ("rules","auto"):
            baseline=session.run(domain=domain)
            if arm=="rules" or route(session,baseline.confirmed)=="rules":
                baseline.queries=3-session.queries
                return baseline
        if arm=="multi":
            r=supervise(session,{"load":(m,["logs","metrics"]),
                                 "path":(m,["logs","traces"])},initial=["logs"])[0]
        elif arm=="fixed":
            r=session.run(m,initial=domain,domain=domain,fixed=True,turns=1)
        else:
            r=session.run(m,initial=["logs"],domain=domain,turns=3)
        r.queries=3-session.queries
        return r

    @classmethod
    def freeze(cls,model):
        keys=set()
        for case in CASES:
            for arm in paid.ARMS:
                for order in permutations(("metrics","traces")):
                    def capture(s,u,n):
                        if paid.size(s,u)>3072 or n!=512:
                            raise ValueError("limit")
                        keys.add(digest([model,s,u,n]))
                        tool=next((k for k in order if k in json.loads(u)["tools"]),None)
                        data=dict(action="abstain",cause="",support=[],contradictions=[],
                                  missing="",reason="stop")
                        if tool:
                            data.update(action="query",tool=tool)
                        return {"data":data}
                    report=cls.execute(case,arm,capture)
                    if report.status=="degraded" or report.calls>4 or report.queries>3:
                        raise ValueError("invalid plan")
        if len(keys)>120:
            raise ValueError("cap")
        return dict(payloads=sorted(keys),inputs=[digest(vars(fixture(c)[0])) for c in CASES],
                    config=digest(CONFIG),per_arm_limit=4,arms=paid.ARMS,max_calls=120,
                    reserve=0.18432,scorer=digest(Path("scripts/inquiry_calibration.py").read_text()))


if __name__=="__main__":
    paid.main(workload=Workload,ledger=Path(os.environ["OPS_PROJECT_LEDGER"]),
              env_file=Path(os.environ["OPS_ENV_FILE"]))

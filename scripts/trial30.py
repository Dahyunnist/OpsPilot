"""One paid reviewer per frozen case. No oracle or case name in model input."""
import hashlib
import json
import sys
import time
import uuid
from decimal import Decimal
from pathlib import Path

from opspilot.autonomous import investigate
from opspilot.sources import Snapshot, profile, TOOLS
from opspilot.model_client import ChatModel
from scripts.profile_trial import samples
from scripts.evaluate_agents import RunBudget
from scripts.evaluate_op2_frozen import run, CAP_USD

# Independent injection parameters, not diagnosis labels.
SIGNALS = [
    ("ConnectionRefused", "tcp.connect", 1240),
    ("CacheTimeout", "redis.get", 800),
    ("GatewayTimeout", "payment.call", 3900),
    ("LockWaitTimeout", "db.lock", 2460),
    ("ResolutionFailure", "dns.lookup", 812),
    ("QueueFull", "queue.publish", 1750),
    ("DiskBusy", "disk.write", 680),
    ("HandshakeTimeout", "tls.handshake", 1820),
]
COMBOS = [(0,1),(2,3),(4,5),(6,7),(1,4),(0,6),(3,7),(2,5),(1,3),(0,7)]


def corpus():
    cases = list(samples())
    start, end = cases[-1][1:3]
    def pair(i):
        error, operation, duration = SIGNALS[i]
        return [("logs", dict(error_type=error)),
                ("traces", dict(operation=operation, duration_ms=duration))]
    variants = [pair(i) for i in range(8)] + [pair(a)+pair(b) for a,b in COMBOS]
    variants += [pair(0)[:1], pair(1)[1:], pair(2)[:1]+pair(3)[1:],
                 [pair(4)[0], ("traces",dict(operation="dns.lookup",duration_ms=2))],
                 [("logs",dict(error_type="Unknown")),("traces",dict(operation="unknown",duration_ms=800))],
                 pair(5)[:1]+pair(6)[1:]]
    for i, variant in enumerate(variants):
        rows = [dict(record_id=f"e{j}",service="orders",timestamp=start,source=s,attributes=a)
                for j,(s,a) in enumerate(variant)]
        cases.append((f"v{i:02}", start, end, rows))
    return cases


def digest(case):
    return hashlib.sha256(json.dumps(case,sort_keys=True).encode()).hexdigest()


def execute(dynamic=False):
    cases = corpus()
    hashes = [digest(c) for c in cases]
    if hashes != json.loads(Path("profiles/trial30.sha256.json").read_text()):
        raise ValueError("input drift")
    uid = str(uuid.uuid4())
    dest = Path("var/op3-private") / f"trial30-{uid}.jsonl"
    cfg = profile("profiles/trial30.json")
    check = run(dest, [c[0] for c in cases[:3]], preflight_only=True,
                max_run_reserve_usd=Decimal("0.37"), run_id=uid, env_file=Path("../opspilot/.env"))
    if check["status"] != "preflight_passed":
        raise RuntimeError("blocked")
    model = ChatModel()
    budget = RunBudget(CAP_USD, Path("reports/api-cost-ledger.jsonl"), model.model, 0.37, uid)

    class Reviewer:
        def complete(self, system, user, limit):
            return budget.call(ChatModel.complete, model, system, user, limit)

    print(uid, flush=True)
    with dest.open("x", encoding="utf8") as out:
        for i, (name, start, end, rows) in enumerate(cases):
            tick = time.perf_counter()
            result = investigate(Snapshot(rows), cfg, "orders", start, end, [Reviewer()],
                                 initial=("logs",) if dynamic else TOOLS, max_queries=2 if dynamic else 0)
            out.write(json.dumps(dict(case=name,sha=hashes[i],ms=(time.perf_counter()-tick)*1000,
                                      peak=budget.spent_usd,**result))+"\n")
            out.flush()
            print(i, result.get("error",result["status"]), round(budget.spent_usd,8),flush=True)
            if result.get("error") in ("ModelError","BudgetLimitExceeded"):
                break


if __name__ == "__main__" and sys.argv[1:] in (["--execute"], ["--execute", "--dynamic"]):
    execute("--dynamic" in sys.argv)

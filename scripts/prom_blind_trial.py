"""Paid prediction and separate local scoring for a frozen synthetic HTTP export."""
import json
import sys
import time
import uuid
from decimal import Decimal
from pathlib import Path

from opspilot.autonomous import investigate
from opspilot.model_client import ChatModel
from opspilot.sources import Snapshot, TOOLS, profile
from scripts.evaluate_agents import RunBudget
from scripts.evaluate_op2_frozen import run, CAP_USD, FROZEN_LIVE_CASES
from scripts.prom_blind_capture import digest

ROOT = Path("var/op3-private/prom-1213-a")
HASHES = {"dev":"e78f45fb7828779c08ade1aff337134859eb01aa5b27c37f7fa10827698f8e86",
          "hold":"2bc9465b8aa9e1bd7b1d81f5ae1c297d0c067e0010c89086a388d3c6a0c29401"}


def frozen(split):
    data = json.loads((ROOT/(split+".json")).read_text())
    if digest(data) != HASHES[split]:
        raise ValueError("input drift")
    return data


def predict(split, variant):
    cases = frozen(split)
    config = profile("profiles/prometheus.json")
    if variant == "baseline":
        if split != "dev":
            raise ValueError("development only")
        config = profile("profiles/trial30.json")
        config["topology"] = {"prometheus":[]}
        config["fields"].extend(["http_status","invalid_parameter","handler","status_code"])
        config.pop("metric_names")
    uid = str(uuid.uuid4())
    output = ROOT/(uid+".jsonl")
    gate = run(output, list(FROZEN_LIVE_CASES), preflight_only=True,
               max_run_reserve_usd=Decimal("0.37"), run_id=uid, env_file=Path("../opspilot/.env"))
    if gate["status"] != "preflight_passed":
        raise RuntimeError("preflight failed")
    model = ChatModel()
    budget = RunBudget(CAP_USD, Path("reports/api-cost-ledger.jsonl"), model.model, 0.37, uid)

    class Reviewer:
        def complete(self, system, user, limit):
            return budget.call(ChatModel.complete, model, system, user, limit)

    print(uid, flush=True)
    with output.open("x") as stream:
        for case in cases:
            start, end, rows = case
            tick = time.perf_counter()
            dynamic = variant == "dynamic"
            result = investigate(Snapshot(rows), config, "prometheus", start, end, [Reviewer()],
                                 initial=("traces",) if dynamic else config.get("sources", TOOLS),
                                 max_queries=int(dynamic))
            stream.write(json.dumps(dict(sha=digest(case), profile=digest(config), variant=variant,
                         elapsed=(time.perf_counter()-tick)*1000, peak=budget.spent_usd, **result))+"\n")
            stream.flush()
            if result.get("error") in ("ModelError","BudgetLimitExceeded"):
                raise RuntimeError("provider stopped")
    print("completed", len(cases), round(budget.spent_usd,8))


def score(split, uid):
    cases = frozen(split)
    rows = [json.loads(line) for line in (ROOT/(str(uuid.UUID(uid))+".jsonl")).read_text().splitlines()]
    if [r["sha"] for r in rows] != list(map(digest,cases)):
        raise ValueError("incomplete or unpaired")
    truth = json.loads((ROOT/"oracle.json").read_text())["truth"]
    for field in ["rules","confirmed"]:
        hits = abstain = errors = 0
        for r in rows:
            if r.get("error"):
                errors += 1
                continue
            expected = "prometheus/invalid_" + truth[r["sha"]]["label"]
            hits += set(r[field]) == {expected}
            abstain += not r[field]
        print(field, "correct",hits,"abstained",abstain,"errors",errors,"wrong",len(rows)-hits-abstain-errors)
    print("p95",round(sorted(r["elapsed"] for r in rows)[int(.95*len(rows)-.00001)]),
          "queries",sum(len(r["events"]) for r in rows), "peak",round(rows[-1]["peak"],8))


if __name__ == "__main__":
    mode, split, arg = sys.argv[1:]
    if mode == "score":
        score(split,arg)
    elif mode == "--execute" and arg in ("baseline","preload","dynamic"):
        predict(split,arg)

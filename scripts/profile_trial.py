"""Explicit paid test of the autonomous path on frozen and synthetic inputs."""
import json
import uuid
from decimal import Decimal
from pathlib import Path
from opspilot.sources import Snapshot, profile
from opspilot.autonomous import investigate
from opspilot.model_client import ChatModel
from scripts.evaluate_agents import RunBudget
from scripts.evaluate_op2_frozen import run, _load_frozen_cases, CAP_USD


def samples():
    for case in _load_frozen_cases()[1]:
        yield case["spec"]["id"], case["start"], case["end"], [
            r for source in case["sources"].values() for r in source["records"]]
    start = "2026-01-01T00:00:00Z"
    rows = [dict(record_id=f"r{i}", service="orders", source=s, timestamp=start, attributes=a)
            for i, (s, a) in enumerate([
                ("logs", dict(error_type="SlowQuery")),
                ("traces", dict(operation="postgres.query", duration_ms=1400)),
                ("metrics", dict(name="db_pool_utilization", value=0.97)),
                ("logs", dict(error_type="PoolTimeout"))])]
    for name, subset in [("slow", rows[:2]), ("pool", rows[2:]), ("compound", rows)]:
        yield name, start, "2026-01-01T00:01:00Z", subset


def trial():
    uid = str(uuid.uuid4())
    dest = Path("var/op3-private") / f"profile-{uid}.jsonl"
    cases = list(samples())
    check = run(dest, [item[0] for item in cases[:3]], preflight_only=True,
                max_run_reserve_usd=Decimal("0.37"), run_id=uid, env_file=Path("../opspilot/.env"))
    if check["status"] != "preflight_passed":
        raise RuntimeError("preflight blocked")
    model = ChatModel()
    budget = RunBudget(CAP_USD, Path("reports/api-cost-ledger.jsonl"), model.model, 0.37, uid)
    config = profile("profiles/lab.json")

    class Reviewer:
        calls = 0

        def complete(self, system, user, limit):
            if self.calls >= 3:
                raise ValueError("turn limit")
            self.calls += 1
            result = budget.call(ChatModel.complete, model, system, user, limit)
            data = result["data"]
            print("action", data.get("action") if data.get("action") in ("query","finish","abstain") else "invalid",
                  "allowed", data.get("tool") in json.loads(user)["tools"], flush=True)
            return result

    print(uid, flush=True)
    with dest.open("x", encoding="utf8") as out:
        for name, start, end, rows in cases:
            reviewer = Reviewer()
            result = investigate(Snapshot(rows), config, "orders", start, end, [reviewer],
                                 initial=("logs",), max_queries=2)
            record = dict(case=name, calls=reviewer.calls, peak=budget.spent_usd, **result)
            out.write(json.dumps(record)+"\n")
            out.flush()
            print(name, reviewer.calls, result.get("error"), list(result["confirmed"]),
                  [e["tool"] for e in result["events"]], budget.spent_usd, flush=True)
            if result.get("error") in ("ModelError", "BudgetLimitExceeded"):
                break


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--execute"]:
        trial()

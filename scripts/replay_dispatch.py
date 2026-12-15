"""Score the unchanged paid responses without network access."""
import json
from pathlib import Path
from .paid_dispatch import ROOT, ARMS, CASES, execute, score, digest

SHA = "1b055b81e82a1c9e268aeade9dc863465686f072b2befd83c0189b19812b4c53"


def replay():
    rows = [json.loads(line) for line in (ROOT/(SHA+".jsonl")).read_text().splitlines()]
    plan = rows[0]["plan"]
    if digest(plan) != SHA:
        raise ValueError("plan mismatch")
    cache = {r["key"]:r["reply"] for r in rows if "reply" in r}
    if not cache.keys() <= set(plan["payloads"]):
        raise ValueError("payload drift")
    def send(s,u,n):
        for model in ("deepseek-v4-flash","deepseek-flash"):
            key = digest([model,s,u,n])
            if key in cache:
                return cache[key]
        raise KeyError("missing response")
    output = dict(plan_sha=SHA,requests=len(cache),first={},offline_replay={},
                  inputs=plan["inputs"],tokens={k:sum(r["usage"][k] for r in cache.values())
                  for k in ["prompt_tokens","completion_tokens"]})
    for arm in ARMS:
        original = [v["row"] for v in rows if v.get("arm")==arm and "row" in v]
        first = next(v["metrics"] for v in rows if v.get("arm")==arm and "metrics" in v)
        output["first"][arm] = first
        revised = []
        for case, previous in zip(CASES,original,strict=True):
            report = execute(case,arm,send)
            if report.calls != previous["calls"] or report.observations != previous["observations"]:
                raise ValueError("path changed")
            revised.append(dict(previous,status=report.status,confirmed=report.confirmed))
        metrics = score(revised)
        for field in ("script_calls","p50_ms","p95_ms"):
            metrics.pop(field)
        metrics["statuses"] = [r["status"] for r in revised]
        output["offline_replay"][arm] = metrics
        print(arm,first["exact"],metrics["exact"],metrics["failed"])
    return output


if __name__ == "__main__":
    result = replay()
    with Path("reports/upgrade-evaluation/paid-dispatch.json").open("x") as stream:
        json.dump(result,stream,indent=2)

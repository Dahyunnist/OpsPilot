"""Local outcome extraction. Do not export messages or raw provider responses."""
import json
from pathlib import Path
from scripts.paid_dispatch import ROOT, ARMS, digest
from scripts.inquiry_calibration import LABELS

PLAN="cb821d79b0159defa14621122f4d1c70bbc595aee6f12f7926193e1e49d46576"


RETEST="0d8b33f89ecbb5325f2794ac5149131b533174902f70bcb3aed1a758ceef9681"


def summarize(plan_id=PLAN):
    log=[json.loads(line) for line in (ROOT/(plan_id+".jsonl")).read_text().splitlines()]
    plan=log[0]["plan"]
    if digest(plan)!=plan_id:
        raise ValueError("plan mismatch")
    rows=[x for x in log if "row" in x]
    replies=[x["reply"] for x in log if "reply" in x]
    out=dict(plan=plan_id,revision="674a9d5" if plan_id==PLAN else "ad7847a",kind="synthetic development",rows=[],
             attempts=sum("intent" in x for x in log),completed=len(replies),
             tokens={k:sum(r["usage"][k] for r in replies)
                     for k in ("prompt_tokens","completion_tokens")})
    for n,sha in enumerate(plan["inputs"]):
        for j,arm in enumerate(ARMS):
            item=dict(arm=arm,input_sha=sha,status="not_run",exact=False)
            out["rows"].append(item)
            idx=n*len(ARMS)+j
            if idx>=len(rows):
                continue
            event=rows[idx]
            if event["arm"]!=arm:
                raise ValueError("arm mismatch")
            row=event["row"]
            confirmed=row["confirmed"]
            known={key for obs in row["observations"] for key in obs["ids"]}
            if any(set(ids)-known for ids in confirmed.values()):
                raise ValueError("citation mismatch")
            exact=set(confirmed)==set(LABELS[n]) and row["status"]!="degraded"
            status=("partial" if confirmed else "error") if row["status"]=="degraded" else (
                "abstain" if not confirmed else "success" if exact else "partial")
            item.update(status=status,exact=exact,confirmed=confirmed,queries=row["reads"],
                        model_steps=row["calls"],provider_requests=row["requests"],
                        peak_usd=round(row["cost"],8),ms=round(row["ms"],3),
                        pending_count=sum(bool(x) for x in row["pending"]),
                        sources=[x["source"] for x in row["observations"]])
    return out


if __name__=="__main__":
    import sys
    retry = sys.argv[1:] == ["--retest"]
    out=summarize(RETEST if retry else PLAN)
    with Path("reports/resume-readiness/retest.json" if retry else "reports/resume-readiness/paid.json").open("x") as target:
        json.dump(out,target,indent=2)
    print(out["attempts"],out["completed"],out["tokens"])
    for arm in ARMS:
        rows=[x for x in out["rows"] if x["arm"]==arm]
        print(arm,sum(x["exact"] for x in rows),[x["status"] for x in rows],
              sum(x.get("provider_requests",0) for x in rows),
              round(sum(x.get("peak_usd",0) for x in rows),8))

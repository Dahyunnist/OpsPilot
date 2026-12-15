"""Disposable local Redis integration, no exposed ports and no model."""
import json
import subprocess
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from opspilot.evidence import Incident, digest
from opspilot.review_cli import review

IMAGE="sha256:858f009f9709ce576febc734aa78b8f6d624b82571f9ddb6bda4377c833b3499"


def docker(*args):
    return subprocess.check_output(["docker","--context","desktop-linux",*args],
                                   text=True,timeout=20).strip()


def now():
    return datetime.now(timezone.utc).isoformat()


def run():
    project="ops-ready-"+uuid.uuid4().hex
    label="com.docker.compose.project="+project
    before=set(docker("ps","-q").splitlines())
    cid=docker("run","--pull=never","--network=none","--name",project,"--label",label,
               "--memory=96m","--cpus=0.5","--tmpfs","/data:rw,size=16m",
               "-d",IMAGE,"redis-server","--save","","--appendonly","no")
    def redis(*args):
        return docker("exec",cid,"redis-cli","--raw",*args)

    def counts():
        lines=redis("INFO","all").splitlines()

        return {line.split(":")[0][10:]:int(line.split("=")[1])
                for line in lines if line.startswith("errorstat_")}

    config=dict(topology={"cache":[]},sources=["logs","metrics"],fields=["code","delta"],
                faults={k:{"logs":dict(field="code",op="eq",value=k),
                           "metrics":dict(field="delta",op="gte",value=1,match={"code":k})}
                        for k in ("WRONGTYPE","ERR")})
    result=dict(image=IMAGE,cases=[],provider_calls=0)
    try:
        result["version"]=next(x for x in redis("INFO","server").splitlines()
                               if x.startswith("redis_version:"))
        for name,ops in [("normal",["GET"]),("type",["LPUSH"]),
                         ("compound",["LPUSH","INCR"]),("missing",["LPUSH"])]:
            if redis("SET","item","text")!="OK":
                raise RuntimeError("setup")
            base=counts()
            start=now()
            tick=time.perf_counter()
            rows=[]
            for op in ops:
                response=redis(op,"item",*(["v"] if op=="LPUSH" else []))
                code=response.split()[0]
                if code=="ERR" and "not an integer" not in response:
                    raise RuntimeError("unexpected error")
                rows.append(dict(source="logs",record_id="l"+str(len(rows)),timestamp=now(),
                                 service="cache",attributes={"code":code}))
            elapsed=(time.perf_counter()-tick)*1000
            end_counts=counts()
            if name!="missing":
                for k,v in end_counts.items():
                    rows.append(dict(source="metrics",record_id="m"+k,timestamp=now(),
                        service="cache",attributes=dict(code=k,delta=v-base.get(k,0))))
            end=max(datetime.now(timezone.utc),datetime.fromisoformat(rows[-1]["timestamp"])+timedelta(microseconds=1))
            inc=Incident("cache",start,end.isoformat(),digest(rows))
            r=review(config,inc,rows)
            recovery=(redis("RENAME","item","previous")=="OK" and redis("LPUSH","item","v")=="1"
                      and redis("SET","item","1")=="OK" and redis("INCR","item")=="2"
                      and redis("SET","item","text")=="OK" and redis("GET","item")=="text")
            result["cases"].append(dict(case=name,ops=ops,window=[start,inc.end],sha=inc.revision,
                status=r.status,predictions=r.confirmed,sources=r.sources,ms=elapsed,recovery=recovery,
                deltas={k:v-base.get(k,0) for k,v in end_counts.items()},responses=[v["attributes"]["code"] for v in rows if v["source"]=="logs"]))
    finally:
        if docker("inspect","-f",'{{index .Config.Labels "com.docker.compose.project"}}',cid)==project:
            docker("stop","-t","4",cid)
            docker("rm",cid)
        result["clean"]=not docker("ps","-aq","--filter","label="+label)
        result["unchanged"]=before==set(docker("ps","-q").splitlines())
        print(result["clean"],result["unchanged"])
    expected=[set(),{"cache/WRONGTYPE"},{"cache/WRONGTYPE","cache/ERR"},set()]
    for row,want in zip(result["cases"],expected,strict=True):
        row["match"]=set(row["predictions"])==want and row["status"]!="degraded"
        print(row["case"],row["match"],row["recovery"])
    with Path("reports/resume-readiness/redis-final.json").open("x") as out:
        json.dump(result,out,indent=2)


if __name__=="__main__":
    run()

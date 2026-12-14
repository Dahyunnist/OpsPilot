"""Local scoring after inference. Missing and contradictory cases require abstention."""
import json
import sys
from pathlib import Path
from statistics import mean

EXPECTED = [
    "slow_sql", "", "", "slow_sql", "pool_pressure", "pool_pressure slow_sql",
    "connection_refused", "cache_timeout", "payment_timeout", "lock_timeout",
    "dns_failure", "queue_saturation", "disk_contention", "tls_timeout",
    "connection_refused cache_timeout", "payment_timeout lock_timeout",
    "dns_failure queue_saturation", "disk_contention tls_timeout",
    "cache_timeout dns_failure", "connection_refused disk_contention", "lock_timeout tls_timeout",
    "payment_timeout queue_saturation", "cache_timeout lock_timeout", "connection_refused tls_timeout",
] + [""] * 6


def score(path):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    if [row["sha"] for row in rows] != json.loads(Path("profiles/trial30.sha256.json").read_text()):
        raise ValueError("incomplete or altered sample set")
    for field in ("rules", "confirmed"):
        old_hits = sum(not r.get("error") and set(r[field]) == {"orders/"+cause}
                       for r,cause in zip(rows[:3], ("slow_sql","pool_pressure","payment_timeout")))
        print(field, "original old exact", old_hits, "/ 3")
        missed, unsafe, failures, incomplete = [], [], [], []
        for i,(row,label) in enumerate(zip(rows, EXPECTED, strict=True)):
            target = {"orders/"+x for x in label.split()}
            actual = set(row.get(field, {}))
            if row.get("error"):
                failures.append(i)
            elif target and not actual:
                missed.append(i)
            elif not target and actual:
                unsafe.append(i)
            elif target != actual:
                incomplete.append(i)
        print(field, "miss", missed, "unsafe", unsafe, "error", failures, "wrong set", incomplete)
    print("peak",rows[-1]["peak"], "avg ms",round(mean(r["ms"] for r in rows)), "p95 ms",round(sorted(r["ms"] for r in rows)[28]))


if __name__ == "__main__":
    score(Path(sys.argv[1]))

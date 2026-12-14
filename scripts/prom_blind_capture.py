"""Capture only isolated Prometheus synthetic API probes. No inference."""
import hashlib
import json
import random
import re
import secrets
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from time import perf_counter

import httpx


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def probes(rng):
    for parameter, values in {
        "query": ["bad(", "up{", "sum(", "[1m]", "up +", "up )"],
        "time": ["oops", "yesterday", "soon", "2026-99-99", "bad-time", "tomorrow"],
        "end": ["1", "-1", "-10", "-60", "-300", "-600"],
        "step": ["0", "-1", "-2", "-5", "-30", "-60"],
        "timeout": ["bad", "one", "1wrong", "nanosecond", "soon", "5bad"],
        "limit": ["-1", "-2", "-3", "-7", "-100", "-23"],
    }.items():
        for i, value in enumerate(values):
            ranged = parameter in ("end", "step") or (parameter != "time" and i % 2)
            params = {"query": "up"}
            if ranged:
                params.update(start="2", end="60", step="5")
            params[parameter] = value
            yield "dev" if not i else "hold", parameter, "query_range" if ranged else "query", params


def capture(port, root):
    root.mkdir(exist_ok=False, parents=True)
    seed = secrets.randbits(64)
    rng = random.Random(seed)
    plan = list(probes(rng))
    rng.shuffle(plan)
    data = {"dev": [], "hold": []}
    truth = {}
    with httpx.Client(base_url=f"http://127.0.0.1:{int(port)}", trust_env=False, timeout=4) as client:
        assert client.get("/api/v1/status/buildinfo").json()["data"]["version"] == "3.7.3"
        for split, parameter, endpoint, params in plan:
            path = "/api/v1/" + endpoint

            def counter():
                prefix = 'prometheus_http_requests_total{code="400",handler="' + path + '"} '
                return float(next(line[len(prefix):] for line in client.get("/metrics").text.splitlines()
                                  if line.startswith(prefix)))

            before = counter()
            start = datetime.now(timezone.utc)
            tick = perf_counter()
            response = client.get(path, params=params)
            ms = round((perf_counter()-tick)*1000, 3)
            delta = counter() - before
            match = re.match(r'invalid parameter "([a-z]+)":', response.json().get("error",""))
            if response.status_code != 400 or not match or delta != 1:
                raise ValueError(f"unexpected probe response {endpoint} {response.status_code} {delta}")
            attrs = [("traces", {"operation":endpoint, "duration_ms":ms,
                      "http_status":400, "invalid_parameter":match[1]}),
                     ("metrics", {"name":"prometheus_http_requests_total","status_code":400,
                                  "value":delta, "handler":endpoint})]
            rows = [dict(source=s, record_id="obs"+str(i), service="prometheus",
                         attributes=a, timestamp=start.isoformat()) for i,(s,a) in enumerate(attrs)]
            case = [start.isoformat(),(datetime.now(timezone.utc)+timedelta(seconds=1)).isoformat(), rows]
            data[split].append(case)
            truth[digest(case)] = {"label":parameter,"input":params}
    (root/"oracle.json").write_text(json.dumps(dict(seed=seed, truth=truth)))
    for split, cases in data.items():
        (root/(split+".json")).write_text(json.dumps(cases))
        print(split, len(cases), digest(cases))


if __name__ == "__main__":
    capture(sys.argv[1], Path(sys.argv[2]))

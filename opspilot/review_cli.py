"""Local snapshot review. CLI never loads credentials or enables model egress."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
from .evidence import Incident, digest, exports
from .inquiry import Session
from .guarded_review import GuardedReview
from .sources import Snapshot, profile
from .supervisor import route, supervise


def review(config, incident, rows, strategy="rules", reviewer=None):
    if digest(rows) != incident.revision:
        raise ValueError("snapshot changed")
    session = Session(Snapshot(rows), config, incident)
    if strategy == "auto":
        baseline = session.run()
        strategy = route(session,baseline.confirmed)
        if strategy == "rules":
            return baseline
    if strategy == "rules":
        return session.run()
    if not isinstance(reviewer, GuardedReview):
        from scripts.inquiry_calibration import Script
        if type(reviewer) is not Script:
            raise PermissionError("guarded reviewer required")
    if strategy == "multi":
        return supervise(session, {
            "load": (reviewer, ["logs","metrics"]),
            "path": (reviewer, ["logs","traces","deployments"]),
        })[0]
    if strategy not in ("single","fixed"):
        raise ValueError("strategy")
    sources = config.get("sources", ("logs","metrics","traces","deployments"))
    initial = [k for k in ("logs","metrics") if k in sources] if strategy == "fixed" else []
    return session.run(reviewer, initial=initial, fixed=strategy == "fixed")


def main(argv=None):
    p = argparse.ArgumentParser()
    options = p.add_mutually_exclusive_group(required=True)
    options.add_argument("--snapshot", type=Path)
    options.add_argument("--exports", type=Path)
    options.add_argument("--demo", action="store_true")
    p.add_argument("--profile")
    p.add_argument("--strategy", choices=["rules","single","multi","auto","fixed"],default="rules")
    args = p.parse_args(argv)
    if args.demo:
        from scripts.inquiry_calibration import fixture, CONFIG, Script
        incident, rows = fixture("ambt")
        result = review(CONFIG,incident,rows,args.strategy,Script())
    else:
        if not args.profile or args.strategy != "rules":
            p.error("external snapshot requires --profile and rules")
        path = args.snapshot or args.exports
        if path.stat().st_size > 2000000:
            p.error("snapshot too large")
        case = json.loads(path.read_text(encoding="utf8"))
        if args.exports:
            rows = list(exports(case["prometheus"],case["jaeger"],case["logs"],case["deployments"]))
            inc = Incident(case["service"],case["start"],case["end"],digest(rows))
        else:
            rows, inc = case["records"], Incident(**case["incident"])
        result = review(profile(args.profile),inc,rows)
    print(json.dumps(dict(result=asdict(result), provider_calls=0, scripted=args.demo)))
    return int(result.status == "degraded")


if __name__ == "__main__":
    raise SystemExit(main())

"""Prepare a flag file for an isolated OpenTelemetry Demo. Never runs Compose."""
import argparse
import hashlib
import json
from pathlib import Path

REVISION = "63649d6d6a59de88fb421b88c3c3a6185b6d21ad"
FILES = {
    "docker-compose.yml": "c9801f63a855f896873d4b0ea75956ab62796b1e90fbedb1d985e36a21fd5b58",
    "docker-compose.minimal.yml": "22f75bacb04f44cd02796b08d7b6e89d935799a8a2b44933871fea4143df8cf7",
    "src/flagd/demo.flagd.json": "1ee5c0258e3e13609ecec75979cee286ab00f442d288112e39e3db8433d176c6",
}
CASES = {
    "control": {},
    "delay": {"imageSlowLoad":"5sec"},
    "cache": {"recommendationCacheFailure":"on"},
    "disconnect": {"paymentUnreachable":"on"},
    "partial": {"paymentFailure":"25%"},
    "catalog": {"productCatalogFailure":"on"},
    "compound": {"paymentFailure":"50%", "cartFailure":"on"},
    "unseen": {"adFailure":"on"},
}


def render(raw, case):
    if hashlib.sha256(raw).hexdigest() != FILES["src/flagd/demo.flagd.json"]:
        raise ValueError("unverified export")
    doc = json.loads(raw)
    for key, flag in doc["flags"].items():
        choice = CASES[case].get(key,"off")
        if choice not in flag["variants"]:
            raise ValueError("unavailable variant")
        flag["defaultVariant"] = choice
        flag.pop("targeting", None)
    if CASES[case].keys() - doc["flags"].keys():
        raise ValueError("missing flag")
    return json.dumps(doc, sort_keys=True, separators=(",",":")).encode()


def prepare(root, case, output):
    for name, expected in FILES.items():
        if hashlib.sha256((root/name).read_bytes()).hexdigest() != expected:
            raise ValueError("deployment drift")
    generated = render((root/"src/flagd/demo.flagd.json").read_bytes(),case)
    if root.resolve() in output.resolve().parents:
        raise ValueError("use an isolated staging directory")
    with output.open("xb") as target:
        target.write(generated)
    return hashlib.sha256(generated).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root",type=Path)
    parser.add_argument("case",choices=CASES)
    parser.add_argument("output",type=Path)
    args = parser.parse_args()
    print(prepare(args.root,args.case,args.output))

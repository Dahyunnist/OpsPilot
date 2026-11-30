"""Write public-schema v2 view of the committed OP-1 host run manifest."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from opspilot.run_manifest import normalize_host_manifest  # noqa: E402


def _lf_bytes(payload: bytes) -> bytes:
    return payload.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def canonical_crlf_sha256(payload: bytes) -> str:
    canonical = _lf_bytes(payload).replace(b"\n", b"\r\n")
    return hashlib.sha256(canonical).hexdigest()


def recorded_text_sha256(path: Path, expected_sha256: str) -> str:
    payload = path.read_bytes()
    lf_digest = hashlib.sha256(_lf_bytes(payload)).hexdigest()
    crlf_digest = canonical_crlf_sha256(payload)
    if expected_sha256 in {lf_digest, crlf_digest}:
        return expected_sha256
    return lf_digest


def normalizer_code_sha256() -> str:
    digest = hashlib.sha256()
    for relative in ("opspilot/run_manifest.py", "scripts/normalize_public_host_manifest.py"):
        payload = _lf_bytes((ROOT / relative).read_bytes())
        digest.update(relative.encode("utf-8") + b"\0" + len(payload).to_bytes(8, "big") + payload)
    return digest.hexdigest()


def main() -> int:
    source_path = ROOT / "reports" / "op1-host-matrix-run-manifest.json"
    source_bytes = source_path.read_bytes()
    source = json.loads(source_bytes.decode("utf-8"))
    report_path = ROOT / source["report_path"]
    truth_path = ROOT / source["gold_source"]
    report_sha256 = recorded_text_sha256(report_path, source["report_sha256"])
    truth_sha256 = recorded_text_sha256(truth_path, source["dataset_sha256"])
    normalized = normalize_host_manifest(
        source,
        source_manifest_sha256=canonical_crlf_sha256(source_bytes),
        report_sha256=report_sha256,
        truth_sha256=truth_sha256,
        normalizer_sha256=normalizer_code_sha256(),
    )
    output = ROOT / "reports" / "op1-host-matrix-public-manifest.json"
    with output.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(normalized, ensure_ascii=False, indent=2) + "\n")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

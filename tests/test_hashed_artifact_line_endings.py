import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.evaluate_s15_mock_ablation import FROZEN_TEST_HASHES, _frozen_manifest_sha256
from scripts.normalize_public_host_manifest import recorded_text_sha256

ROOT = Path(__file__).resolve().parents[1]
HASHED_PATHS = (
    "data/benchmark/manifest.json",
    "data/benchmark/test.jsonl",
    "data/benchmark/labels/test.json",
    "data/causal-benchmark/manifest.json",
    "data/causal-benchmark/test.jsonl",
    "data/causal-benchmark/labels/test.json",
    "lab/scenarios/truth.json",
    "reports/op1-host-matrix.json",
    "reports/op1-host-matrix-run-manifest.json",
    "reports/op1-host-matrix-public-manifest.json",
    "scripts/normalize_public_host_manifest.py",
    "scripts/evaluate_s15_mock_ablation.py",
    "opspilot/run_manifest.py",
    "opspilot/investigator.py",
    "opspilot/routing.py",
    "opspilot/cli.py",
)


def _normalized_newlines(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def _sha256_lf(data: bytes) -> str:
    return hashlib.sha256(_normalized_newlines(data)).hexdigest()


def _sha256_crlf(data: bytes) -> str:
    return hashlib.sha256(_normalized_newlines(data).replace(b"\n", b"\r\n")).hexdigest()


class HashedArtifactLineEndingTests(unittest.TestCase):
    def test_hash_inputs_have_lf_checkout_policy(self):
        for path in HASHED_PATHS:
            with self.subTest(path=path):
                result = subprocess.run(
                    ["git", "check-attr", "eol", "--", path],
                    cwd=ROOT, check=True, capture_output=True, text=True,
                    encoding="utf-8", errors="replace")
                self.assertEqual(f"{path}: eol: lf", result.stdout.strip())

    def test_frozen_hashes_are_verified_without_loading_gold_payloads(self):
        benchmark = ROOT / "data" / "causal-benchmark"
        manifest_bytes = (benchmark / "manifest.json").read_bytes()
        self.assertEqual(FROZEN_TEST_HASHES["manifest_sha256"],
            _frozen_manifest_sha256(manifest_bytes))
        self.assertEqual(FROZEN_TEST_HASHES["data_sha256"],
            _sha256_lf((benchmark / "test.jsonl").read_bytes()))
        self.assertEqual(FROZEN_TEST_HASHES["labels_sha256"],
            _sha256_lf((benchmark / "labels" / "test.json").read_bytes()))


    def test_recorded_artifact_hash_accepts_newline_only_change(self):
        expected = _sha256_crlf(b"{\"artifact\":1}\n")
        with self.subTest(variant="lf"), tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "artifact.json"
            path.write_bytes(b"{\"artifact\":1}\n")
            self.assertEqual(expected, recorded_text_sha256(path, expected))
            path.write_bytes(b"{\"artifact\":2}\n")
            self.assertNotEqual(expected, recorded_text_sha256(path, expected))
        with self.subTest(variant="crlf"), tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "artifact.json"
            path.write_bytes(b"{\"artifact\":1}\r\n")
            self.assertEqual(expected, recorded_text_sha256(path, expected))

    def test_manifest_hash_is_stable_for_lf_and_crlf_bytes(self):
        lf = b"{\"schema_version\":1}\n{\"case_count\":3}\n"
        crlf = lf.replace(b"\n", b"\r\n")
        self.assertEqual(_frozen_manifest_sha256(lf), _frozen_manifest_sha256(crlf))


    def test_op1_historical_artifact_hashes_match_only_newline_variants(self):
        manifest = json.loads((ROOT / "reports" / "op1-host-matrix-run-manifest.json").read_text(encoding="utf-8"))
        report = (ROOT / manifest["report_path"]).read_bytes()
        truth = (ROOT / manifest["gold_source"]).read_bytes()
        self.assertIn(manifest["report_sha256"], {_sha256_lf(report), _sha256_crlf(report)})
        self.assertEqual(manifest["dataset_sha256"], _sha256_lf(truth))


if __name__ == "__main__":
    unittest.main()

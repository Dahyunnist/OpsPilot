import subprocess
import unittest
from pathlib import Path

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
)


class HashedArtifactLineEndingTests(unittest.TestCase):
    def test_hash_inputs_have_lf_checkout_policy(self):
        for path in HASHED_PATHS:
            with self.subTest(path=path):
                result = subprocess.run(
                    ["git", "check-attr", "eol", "--", path],
                    cwd=ROOT, check=True, capture_output=True, text=True,
                    encoding="utf-8", errors="replace")
                self.assertEqual(f"{path}: eol: lf", result.stdout.strip())


if __name__ == "__main__":
    unittest.main()

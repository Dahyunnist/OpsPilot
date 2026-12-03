from __future__ import annotations

import math
import unittest

from opspilot.run_manifest import normalize_host_manifest, validate_public_manifest


def synthetic_source(*, cost=0.25, cost_status="measured", cost_blocker=None, model_id="synthetic-model"):
    source = {
        "project": "OpsPilot",
        "run_id": "synthetic-public-projection-run",
        "git_sha": "a" * 40,
        "dataset_id": "synthetic-dataset",
        "dataset_sha256": "b" * 64,
        "report_sha256": "c" * 64,
        "split": "test",
        "model_id": model_id,
        "gold_source": "synthetic-labels",
        "cost_usd_estimate": cost,
        "started_at": "2026-11-30T00:00:00Z",
        "ended_at": "2026-11-30T00:00:01Z",
        "status": "completed",
        "case_count": 1,
        "passed_count": 1,
        "failed_count": 0,
        "max_steps": 1,
        "python_version": "3.11",
        "service_image": "synthetic-image",
        "docker_cli_client": "synthetic-cli",
        "events": [],
        "telemetry_evidence": [],
    }
    if cost_status is not None:
        source["cost_status"] = cost_status
    if cost_blocker is not None:
        source["cost_blocker"] = cost_blocker
    return source


def project(source):
    return normalize_host_manifest(source, source_manifest_sha256="d" * 64,
        report_sha256="c" * 64, truth_sha256="b" * 64, normalizer_sha256="e" * 64)


class PublicCostProjectionTests(unittest.TestCase):
    def test_null_cost_and_blocker_survive_public_projection(self):
        for status in ("unmeasured", "blocked"):
            with self.subTest(status=status):
                public = project(synthetic_source(cost=None, cost_status=status,
                    cost_blocker="usage_not_recorded"))
                self.assertEqual([], validate_public_manifest(public))
                self.assertIsNone(public["cost_usd"])
                self.assertIsNone(public["budget"]["spent_usd"])
                self.assertEqual(status, public["cost_status"])
                self.assertEqual(status, public["budget"]["status"])
                self.assertEqual("usage_not_recorded", public["cost_blocker"])
                self.assertEqual("blocked", public["field_status"]["cost_usd"])
                self.assertEqual("blocked", public["field_status"]["budget.spent_usd"])
                self.assertIn("cost_usd", public["blocked_fields"])
                self.assertEqual("blocked", public["conformance_status"])

    def test_failed_source_remains_blocked_in_public_projection(self):
        source = synthetic_source()
        source.update(status="failed", passed_count=0, failed_count=1)
        public = project(source)
        self.assertEqual("blocked", public["status"])
        self.assertEqual("failed", public["source_status"])
        self.assertEqual("blocked", public["conformance_status"])
        self.assertEqual([], validate_public_manifest(public))

    def test_public_cost_block_state_requires_matching_budget_state(self):
        public = project(synthetic_source(cost=None, cost_status="blocked",
            cost_blocker="usage_not_recorded"))
        public["budget"]["status"] = "cap_not_recorded"
        self.assertIn("budget values must match the recorded run cost", validate_public_manifest(public))

    def test_projection_rejects_unlabeled_null_cost_without_coercing(self):
        for status, blocker in ((None, None), ("blocked", None)):
            with self.subTest(status=status, blocker=blocker):
                with self.assertRaisesRegex(ValueError, "invalid normalized public manifest"):
                    project(synthetic_source(cost=None, cost_status=status, cost_blocker=blocker))

    def test_projection_rejects_zero_cost_claimed_as_unmeasured(self):
        with self.assertRaisesRegex(ValueError, "invalid normalized public manifest"):
            project(synthetic_source(cost=0, cost_status="unmeasured",
                cost_blocker="usage_not_recorded"))

    def test_public_cost_rejects_non_finite_value(self):
        public = project(synthetic_source())
        public["cost_usd"] = math.inf
        public["budget"]["spent_usd"] = math.inf
        self.assertTrue(any("cost_usd must be a finite non-negative number" in error
                            for error in validate_public_manifest(public)))

    def test_no_model_projection_cannot_claim_null_cost(self):
        with self.assertRaisesRegex(ValueError, "invalid normalized public manifest"):
            project(synthetic_source(cost=None, cost_status="blocked",
                cost_blocker="usage_not_recorded", model_id="none"))


if __name__ == "__main__":
    unittest.main()

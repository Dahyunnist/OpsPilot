from __future__ import annotations

import math
import unittest

from opspilot.run_manifest import build_op_run_manifest, validate_op_run_manifest


def model_manifest(**overrides):
    value = {
        "schema_version": 1,
        "project": "OpsPilot",
        "run_id": "synthetic-cost-status-run",
        "evaluation_id": "synthetic_cost_status_check",
        "dataset_id": "synthetic-dataset-v1",
        "dataset_sha256": "a" * 64,
        "truth_sha256": "b" * 64,
        "split": "test",
        "evaluator_sha256": "c" * 64,
        "result_fingerprint_sha256": "d" * 64,
        "git_sha": "e" * 40,
        "model_id": "synthetic-model-v1",
        "prompt_sha": "f" * 64,
        "tool_schema_sha": "1" * 64,
        "runtime_digest": "2" * 64,
        "max_steps": 4,
        "max_tokens": 256,
        "scorer_sha": "3" * 64,
        "gold_source": "independent",
        "cost_usd_estimate": 0.25,
        "trace_id": None,
        "started_at": "2026-11-30T00:00:00Z",
        "ended_at": "2026-11-30T00:00:01Z",
        "parameters": {"fixture": "synthetic"},
        "status": "completed",
    }
    value.update(overrides)
    return value


class OpRunCostStatusTests(unittest.TestCase):
    def test_allows_null_cost_only_with_unmeasured_or_blocked_reason(self):
        for state in ("unmeasured", "blocked"):
            with self.subTest(state=state):
                manifest = model_manifest(cost_usd_estimate=None, cost_status=state,
                    cost_blocker="synthetic_usage_unavailable")
                self.assertEqual([], validate_op_run_manifest(manifest))

    def test_rejects_null_cost_without_status_or_reason(self):
        cases = (
            {"cost_usd_estimate": None},
            {"cost_usd_estimate": None, "cost_status": "blocked"},
            {"cost_usd_estimate": None, "cost_status": "measured", "cost_blocker": "synthetic"},
            {"cost_usd_estimate": None, "cost_status": "blocked", "cost_blocker": "reason with details"},
        )
        for overrides in cases:
            with self.subTest(fields=sorted(overrides)):
                self.assertTrue(validate_op_run_manifest(model_manifest(**overrides)))

    def test_rejects_malformed_cost_status_without_raising(self):
        manifest = model_manifest(cost_usd_estimate=None, cost_status=[],
            cost_blocker="synthetic_usage_unavailable")
        self.assertTrue(validate_op_run_manifest(manifest))

    def test_accepts_measured_finite_cost(self):
        manifest = model_manifest(cost_usd_estimate=0.25, cost_status="measured")
        self.assertEqual([], validate_op_run_manifest(manifest))

    def test_rejects_zero_cost_claimed_as_unmeasured(self):
        manifest = model_manifest(cost_usd_estimate=0.0, cost_status="unmeasured",
            cost_blocker="synthetic_usage_unavailable")
        self.assertTrue(validate_op_run_manifest(manifest))

    def test_rejects_negative_and_non_finite_cost(self):
        for cost in (-0.01, math.nan, math.inf, -math.inf):
            with self.subTest(cost_kind="finite" if math.isfinite(cost) else "non-finite"):
                self.assertTrue(validate_op_run_manifest(model_manifest(cost_usd_estimate=cost)))

    def test_no_model_run_still_requires_zero_cost(self):
        manifest = model_manifest(model_id="none", prompt_sha=None, tool_schema_sha=None,
            runtime_digest=None, cost_usd_estimate=None, cost_status="blocked",
            cost_blocker="synthetic_usage_unavailable")
        self.assertTrue(any("model_id none requires zero estimated cost" in error
                            for error in validate_op_run_manifest(manifest)))

    def test_builder_carries_explicit_unmeasured_cost_state(self):
        fields = model_manifest(cost_usd_estimate=None, cost_status="unmeasured",
            cost_blocker="synthetic_usage_unavailable")
        fields.pop("schema_version")
        built = build_op_run_manifest(**fields)
        self.assertIsNone(built["cost_usd_estimate"])
        self.assertEqual("unmeasured", built["cost_status"])
        self.assertEqual("synthetic_usage_unavailable", built["cost_blocker"])


if __name__ == "__main__":
    unittest.main()

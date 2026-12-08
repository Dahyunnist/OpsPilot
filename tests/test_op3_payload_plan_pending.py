from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import prepare_op3_three_case_payload_plan as planner
from scripts.evaluate_op2_frozen import CAP_USD, FIXED_WORST_CASE_USD


class PendingPayloadPlanTests(unittest.TestCase):
    def test_plan_binds_current_static_hashes_and_stays_non_executable(self):
        with tempfile.TemporaryDirectory() as temp:
            source_path = Path(temp) / "authorization.json"
            source_path.write_text(json.dumps({
                "authorization": {"reserve_usd": FIXED_WORST_CASE_USD},
                "budget": {"project_cap_usd": CAP_USD},
            }), encoding="utf-8")
            with patch.object(planner, "SOURCE_PLAN", source_path):
                plan = planner.build_plan("b36a9c6a-5e2b-4d23-b284-a09cf4f09b83")
        self.assertFalse(plan["executable"])
        self.assertEqual(18, plan["scope"]["max_provider_requests"])
        self.assertEqual(0.37, plan["scope"]["reserve_ceiling_usd"])
        self.assertEqual(3.00, plan["scope"]["project_cap_usd"])
        self.assertEqual(0, plan["payload_review"]["old_review_static_hash_matches"])
        self.assertEqual(15, len(plan["payload_review"]["static_requests"]))
        self.assertEqual(3, plan["payload_review"]["dynamic_adjudicator_count"])
        self.assertEqual(0, plan["validation"]["provider_requests"])
        self.assertEqual(0, plan["preflight"]["inference_calls"])
        self.assertFalse(plan["execution_gate"]["passed"])
        for item in plan["payload_review"]["static_requests"]:
            self.assertEqual(64, len(item["request_body_sha256"]))
            self.assertNotIn("payload", item)
            self.assertNotIn("content", item)

    def test_plan_refuses_source_authorization_with_different_reserve(self):
        with tempfile.TemporaryDirectory() as temp:
            source_path = Path(temp) / "authorization.json"
            source_path.write_text(json.dumps({
                "authorization": {"reserve_usd": 0.0230226},
                "budget": {"project_cap_usd": CAP_USD},
            }), encoding="utf-8")
            with patch.object(planner, "SOURCE_PLAN", source_path):
                with self.assertRaisesRegex(ValueError, "source authorization budget differs"):
                    planner.build_plan("b36a9c6a-5e2b-4d23-b284-a09cf4f09b83")


if __name__ == "__main__":
    unittest.main()

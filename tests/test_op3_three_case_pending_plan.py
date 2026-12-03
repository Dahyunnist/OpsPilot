import json
from pathlib import Path
import tempfile
import unittest

from scripts.evaluate_op2_frozen import FROZEN_LIVE_CASES, STRATEGIES, _load_frozen_cases
from scripts.prepare_op3_three_case_draft import build_draft, write_draft


class Op3ThreeCasePendingPlanTests(unittest.TestCase):
    def test_draft_binds_exact_authorized_snapshots_and_stays_non_executable(self):
        plan = build_draft("a6e7f653-6b39-45fc-a13f-e3a03ce57d8a")
        _frozen, cases = _load_frozen_cases(set(FROZEN_LIVE_CASES))
        expected_hashes = {case["spec"]["id"]: case["snapshot_sha256"] for case in cases}
        self.assertEqual(list(FROZEN_LIVE_CASES), plan["scope"]["case_ids"])
        self.assertEqual(expected_hashes, plan["scope"]["snapshot_sha256"])
        self.assertEqual(list(STRATEGIES), plan["scope"]["strategies"])
        self.assertEqual(18, plan["scope"]["max_provider_requests"])
        self.assertEqual(512, plan["scope"]["max_completion_tokens"])
        self.assertEqual("reported_passed_unverified", plan["provider_preflight_attestation"]["status"])
        self.assertIsNone(plan["provider_preflight_attestation"]["observed_at"])
        self.assertIsNone(plan["provider_preflight_attestation"]["source_artifact_sha256"])
        self.assertFalse(plan["executable"])
        self.assertFalse(plan["execution_gate"]["passed"])

    def test_writer_refuses_overwrite_and_plan_omits_account_values(self):
        run_id = "a6e7f653-6b39-45fc-a13f-e3a03ce57d8a"
        with tempfile.TemporaryDirectory() as temp:
            path, digest, plan = write_draft(Path(temp), run_id)
            serialized = path.read_text(encoding="utf-8")
            self.assertEqual(64, len(digest))
            self.assertEqual(plan["run_id"], json.loads(serialized)["run_id"])
            for forbidden in ("total_balance", "balance_infos", "api_key", "cumulative_peak_usd",
                    "prior_ledger_peak_usd", "remaining_after_worst_case_usd"):
                self.assertNotIn(forbidden, serialized)
            with self.assertRaises(FileExistsError):
                write_draft(Path(temp), run_id)


if __name__ == "__main__":
    unittest.main()

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.evaluate_op2_frozen import FIXED_WORST_CASE_USD, CAP_USD
from scripts.prepare_op3_three_case_draft import (
    _validate_source_budget, build_draft, write_draft,
)


class Op3ThreeCasePendingPlanTests(unittest.TestCase):
    def test_draft_uses_current_user_authorized_reserve_and_cap(self):
        draft = build_draft("a6e7f653-6b39-45fc-a13f-e3a03ce57d8a")
        self.assertEqual("reports/op3-three-case-user-authorization-2026-12-07.json",
                         draft["source_authorization_plan"]["path"])
        self.assertEqual(FIXED_WORST_CASE_USD, draft["budget"]["reserve_ceiling_usd"])
        self.assertEqual(CAP_USD, draft["budget"]["project_cap_usd"])
        self.assertFalse(draft["executable"])

    def test_source_budget_must_match_current_run_reserve_and_cap(self):
        with self.assertRaisesRegex(ValueError, "source authorization budget is unavailable"):
            _validate_source_budget([])
        source = {
            "authorization": {"reserve_usd": FIXED_WORST_CASE_USD},
            "budget": {"project_cap_usd": CAP_USD},
        }
        _validate_source_budget(source)
        source["authorization"]["reserve_usd"] = 0.0230226
        with self.assertRaisesRegex(ValueError, "source authorization budget differs"):
            _validate_source_budget(source)
        source["authorization"]["reserve_usd"] = FIXED_WORST_CASE_USD
        source["budget"]["project_cap_usd"] = CAP_USD / 2
        with self.assertRaisesRegex(ValueError, "source authorization budget differs"):
            _validate_source_budget(source)
        source["budget"]["project_cap_usd"] = CAP_USD
        source["authorization"]["reserve_usd"] = float("nan")
        with self.assertRaisesRegex(ValueError, "source authorization budget differs"):
            _validate_source_budget(source)
        source["authorization"]["reserve_usd"] = "unknown"
        with self.assertRaisesRegex(ValueError, "source authorization budget is invalid"):
            _validate_source_budget(source)

    def test_writer_refuses_overwrite_and_plan_omits_account_values(self):
        run_id = "a6e7f653-6b39-45fc-a13f-e3a03ce57d8a"
        plan_stub = {
            "artifact_type": "op3_three_case_paid_run_draft",
            "run_id": run_id,
            "executable": False,
            "balance": "not_recorded",
        }
        with tempfile.TemporaryDirectory() as temp:
            with patch("scripts.prepare_op3_three_case_draft.build_draft", return_value=plan_stub):
                path, digest, plan = write_draft(Path(temp), run_id)
            serialized = path.read_text(encoding="utf-8")
            self.assertEqual(64, len(digest))
            self.assertEqual(plan["run_id"], json.loads(serialized)["run_id"])
            for forbidden in ("total_balance", "balance_infos", "api_key", "cumulative_peak_usd",
                    "prior_ledger_peak_usd", "remaining_after_worst_case_usd"):
                self.assertNotIn(forbidden, serialized)
            with self.assertRaises(FileExistsError):
                with patch("scripts.prepare_op3_three_case_draft.build_draft", return_value=plan_stub):
                    write_draft(Path(temp), run_id)


if __name__ == "__main__":
    unittest.main()

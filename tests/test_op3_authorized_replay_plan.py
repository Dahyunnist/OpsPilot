from datetime import datetime, timedelta, timezone
import hashlib
import unittest

from scripts.evaluate_op2_frozen import _blocked_artifact_inventory, _load_historical_provider_preflight
from scripts.prepare_op3_authorized_replay import _validate_preflight_report


class AuthorizedReplayPlanPreflightTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 15, 13, 30, tzinfo=timezone.utc)
        self.report = {
            "started_at": self.now.isoformat(),
            "provider_preflight": {
                "fresh": True,
                "balance_available": True,
                "balance_currencies_available": ["CNY"],
                "inference_preflight": "GET /models succeeded",
            },
            "model": {
                "configured_id": "deepseek-v4-flash",
                "provider_model_ids": ["deepseek-flash"],
            },
            "budget": {"provider_request_attempts": 0, "actual_run_peak_usd": 0.0},
        }

    def test_accepts_recent_balance_and_model_preflight_with_zero_inference(self):
        checked_at, model_ids = _validate_preflight_report(self.report, self.now + timedelta(minutes=5))
        self.assertEqual(self.now.isoformat(), checked_at)
        self.assertEqual(["deepseek-flash"], model_ids)

    def test_rejects_stale_preflight_and_any_prior_inference(self):
        with self.assertRaisesRegex(ValueError, "one-hour freshness"):
            _validate_preflight_report(self.report, self.now + timedelta(hours=1, seconds=1))
        self.report["budget"]["provider_request_attempts"] = 1
        with self.assertRaisesRegex(ValueError, "zero-inference"):
            _validate_preflight_report(self.report, self.now)

    def test_accepts_run_bound_redacted_host_artifact(self):
        run_id = "a977d04e-0ed0-4d49-9e8b-ef65bbd45d07"
        report = {
            "artifact_type": "op3_three_case_provider_preflight", "run_id": run_id,
            "plan_sha256": "a" * 64, "observed_at": self.now.isoformat(),
            "status": "preflight_passed", "balance_available": True, "cny_available": True,
            "model_list_ok": True, "fresh": True, "snapshot_hashes_verified": True,
            "dataset_spec_sha256": "b" * 64,
            "case_ids": ["case-a", "case-b", "case-c"],
            "snapshot_sha256": {"case-a": "c" * 64, "case-b": "d" * 64, "case-c": "e" * 64},
            "strategies": ["rules", "single", "multi", "auto"], "case_count": 3,
            "max_provider_requests": 18, "max_run_reserve_usd": 0.0230226,
            "project_cap_usd": 0.6, "budget_gate": "passed", "inference_calls": 0,
        }
        checked_at, model_ids = _validate_preflight_report(report, self.now + timedelta(minutes=1))
        self.assertEqual(self.now.isoformat(), checked_at)
        self.assertEqual([], model_ids)
        report["inference_calls"] = 1
        with self.assertRaisesRegex(ValueError, "zero-inference"):
            _validate_preflight_report(report, self.now + timedelta(minutes=1))

    def test_historical_loader_binds_redacted_artifact_hash_scope_and_draft(self):
        from pathlib import Path
        import json
        import tempfile
        from scripts.evaluate_op2_frozen import FIXED_WORST_CASE_USD

        run_id = "a977d04e-0ed0-4d49-9e8b-ef65bbd45d07"
        now = datetime.now(timezone.utc)
        report = {
            "artifact_type": "op3_three_case_provider_preflight", "run_id": run_id,
            "plan_sha256": "a" * 64, "observed_at": now.isoformat(),
            "status": "preflight_passed", "balance_available": True, "cny_available": True,
            "model_list_ok": True, "fresh": True, "snapshot_hashes_verified": True,
            "dataset_spec_sha256": "b" * 64,
            "case_ids": ["case-a", "case-b", "case-c"],
            "snapshot_sha256": {"case-a": "c" * 64, "case-b": "d" * 64, "case-c": "e" * 64},
            "strategies": ["rules", "single", "multi", "auto"], "case_count": 3,
            "max_provider_requests": 18, "max_run_reserve_usd": float(FIXED_WORST_CASE_USD),
            "project_cap_usd": 0.6, "budget_gate": "passed", "inference_calls": 0,
        }
        with tempfile.TemporaryDirectory() as temp:
            evidence_path = Path(temp) / "preflight.json"
            evidence_path.write_bytes(b"\xef\xbb\xbf" + json.dumps(report).encode("utf-8"))
            plan = {
                "confirmed_draft_plan": {"sha256": "a" * 64},
                "scope": {"spec_sha256": "b" * 64, "case_ids": report["case_ids"],
                    "snapshot_sha256": report["snapshot_sha256"],
                    "strategies": report["strategies"]},
                "budget": {"run_reserve_usd": report["max_run_reserve_usd"], "project_cap_usd": 0.6},
                "provider_preflight_evidence": {"source": str(evidence_path.resolve()),
                    "source_sha256": hashlib.sha256(evidence_path.read_bytes()).hexdigest(),
                    "source_run_id": run_id, "observed_at": report["observed_at"],
                    "max_age_seconds": 3600, "confirmed_draft_plan_sha256": "a" * 64},
            }
            loaded = _load_historical_provider_preflight(evidence_path, plan, "deepseek-v4-flash")
            self.assertTrue(loaded["model_list_attested"])
            self.assertEqual([], loaded["provider_model_ids"])
            evidence_path.write_text(json.dumps({**report, "model_list_ok": False}), encoding="utf-8")
            plan["provider_preflight_evidence"]["source_sha256"] = hashlib.sha256(
                evidence_path.read_bytes()).hexdigest()
            with self.assertRaisesRegex(ValueError, "does not match the approved run scope"):
                _load_historical_provider_preflight(evidence_path, plan, "deepseek-v4-flash")

    def test_missing_legacy_preflight_is_explicitly_recorded_as_superseded(self):
        rows = _blocked_artifact_inventory()
        legacy = next(row for row in rows if row["path"].endswith(
            "op3-multiagent-final-6b03e236-6a28-4f40-b752-a6325f522cb3.json"))
        self.assertEqual("missing_legacy_preflight_replaced_by_run_bound_evidence", legacy["status"])
        self.assertNotIn("sha256", legacy)


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import unittest
import json
import hashlib
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest.mock import patch

from opspilot.strategy_eval import CAUSES, STRATEGIES
from opspilot.run_manifest import validate_op_run_artifact
from scripts.evaluate_op2_frozen import (STRATEGIES as RUNNER_STRATEGIES, _load_frozen_cases,
    _load_request_checkpoints, _prior_completed_requests, _prior_subset_spend,
    _refuse_unavailable_paid_response, _check_prior_paid_replay_key, _total_cap_covers,
    _planned_requests, _validate_new_run_id, _validate_prompt_payload,
    _bind_request_audit_scope, AUTHORIZATION_SCOPE,
    FROZEN_LIVE_CASES, PriorPaidResponseUnavailable, _validate_authorized_retest_plan, main, run)
from scripts.evaluate_agents import BudgetLimitExceeded, DuplicateBudgetRequest, RunBudget


class FrozenOp3EvaluationTests(unittest.TestCase):
    def test_evaluation_code_provenance_includes_live_root_cause_implementation(self):
        from scripts.evaluate_op2_frozen import EVALUATION_CODE_HASH_FILES, _evaluation_code_sha256

        hashes = _evaluation_code_sha256()
        self.assertEqual(set(EVALUATION_CODE_HASH_FILES), set(hashes))
        self.assertEqual(
            hashlib.sha256((Path(__file__).resolve().parents[1]
                / EVALUATION_CODE_HASH_FILES["live_investigation"]).read_bytes()).hexdigest(),
            hashes["live_investigation"],
        )

    def test_request_audit_binds_charges_to_ledger_run_without_marking_reuse_as_charged(self):
        run_id = "run-123"
        completed = _bind_request_audit_scope({"status": "completed", "case_id": "synthetic-1"}, run_id)
        self.assertEqual(run_id, completed["evaluation_run_id"])
        self.assertEqual(run_id, completed["ledger_run_id"])
        self.assertEqual(run_id, completed["request_scope"])
        self.assertEqual("charged_in_this_run", completed["ledger_attribution"])

        failed_request = _bind_request_audit_scope({"status": "failed_or_blocked",
            "error_type": "ModelError"}, run_id)
        self.assertEqual(run_id, failed_request["ledger_run_id"])

        budget_block = _bind_request_audit_scope({"status": "failed_or_blocked",
            "error_type": "BudgetLimitExceeded"}, run_id)
        reused = _bind_request_audit_scope({"status": "reused_checkpoint"}, run_id)
        for row in (budget_block, reused):
            self.assertIsNone(row["ledger_run_id"])
            self.assertNotIn("request_scope", row)
            self.assertEqual("not_charged_in_this_run", row["ledger_attribution"])

    def test_run_budget_keeps_caller_supplied_run_identity(self):
        with TemporaryDirectory() as temp:
            run_id = "076b2ef2-4e61-4d65-9622-ecaab02268d1"
            budget = RunBudget(0.60, Path(temp) / "ledger.jsonl", "deepseek-v4-flash",
                run_limit_usd=0.0230226, run_id=run_id)
            self.assertEqual(run_id, budget.run_id)

    def test_runner_rejects_reused_or_invalid_run_id_before_provider_preflight(self):
        with TemporaryDirectory() as temp:
            ledger = Path(temp) / "ledger.jsonl"
            run_id = "076b2ef2-4e61-4d65-9622-ecaab02268d1"
            _validate_new_run_id(run_id, ledger)
            ledger.write_text(json.dumps({"kind": "run_summary", "run_id": run_id}) + "\n",
                encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "already exists"):
                _validate_new_run_id(run_id, ledger)
            with self.assertRaisesRegex(ValueError, "must be a UUID"):
                _validate_new_run_id("old-r3-run", ledger)

    def test_request_plan_matches_frozen_auto_routes_and_deduplicates_identical_strategy_prompts(self):
        _frozen, cases = _load_frozen_cases(set(FROZEN_LIVE_CASES))
        all_strategies = _planned_requests(cases, STRATEGIES)
        rules_auto = _planned_requests(cases, ("rules", "auto"))
        self.assertEqual(3, len(all_strategies["per_case"]))
        self.assertTrue(all(row["auto_route"] in {"rules", "single", "multi"}
            for row in all_strategies["per_case"]))
        self.assertEqual(sum(row["max_provider_requests"] for row in all_strategies["per_case"]),
            all_strategies["max_provider_requests"])
        self.assertTrue(all(row["max_provider_requests"] == 0 for row in rules_auto["per_case"]
            if row["auto_route"] == "rules"))

    def test_budget_accepts_integer_strings_and_charges_provider_usage(self):
        with TemporaryDirectory() as temp:
            ledger = Path(temp) / "ledger.jsonl"
            budget = RunBudget(1.0, ledger, "deepseek-v4-flash")
            metadata = {"case_id": "case", "system_sha256": "a" * 64,
                "user_payload_sha256": "b" * 64, "token_budget": 100}
            response = {"usage": {"prompt_tokens": "100", "completion_tokens": "20",
                "prompt_tokens_details": '{"cached_tokens":"25"}'}}
            self.assertEqual(response, budget.call(lambda *_: response,
                SimpleNamespace(max_tokens=100), "system", "user", 100, metadata))
            row = json.loads(ledger.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual("reported", row["usage_status"])
            self.assertEqual(100, row["input_tokens"])
            self.assertEqual(25, row["cached_input_tokens"])
            self.assertEqual("provider_usage", row["cost_basis"])

    def test_malformed_usage_charged_at_peak_and_checkpoint_refuses_reuse(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            ledger = root / "ledger.jsonl"
            checkpoint = root / "requests.jsonl"
            metadata = {"case_id": "case", "system_sha256": "a" * 64,
                "user_payload_sha256": "b" * 64, "token_budget": 100}
            budget = RunBudget(1.0, ledger, "deepseek-v4-flash")
            response = {"data": {"ok": True}, "usage": {"prompt_tokens": "bad",
                "completion_tokens": "20", "prompt_tokens_details": "not-json"}}
            self.assertEqual(response, budget.call(lambda *_: response,
                SimpleNamespace(max_tokens=100), "system", "user", 100, metadata))
            row = json.loads(ledger.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual("unknown_estimated", row["usage_status"])
            self.assertEqual("request_peak_reserve", row["cost_basis"])
            self.assertEqual(row["reserve_usd"], row["peak_rate_estimate_usd"])
            self.assertIsNone(row["input_tokens"])

            checkpoint.write_text(json.dumps({**metadata, "status": "completed", "response": response}) + "\n",
                encoding="utf-8")
            reused, uncertain = _load_request_checkpoints(checkpoint)
            key = ("case", "a" * 64, "b" * 64, 100)
            self.assertNotIn(key, reused)
            self.assertIn(key, uncertain)
            with self.assertRaises(PriorPaidResponseUnavailable):
                _refuse_unavailable_paid_response(key, set(), uncertain)
            resumed = RunBudget(1.0, ledger, "deepseek-v4-flash")
            with self.assertRaises(DuplicateBudgetRequest):
                resumed.call(lambda *_: self.fail("duplicate request reached provider"),
                    SimpleNamespace(max_tokens=100), "system", "user", 100, metadata)
            self.assertEqual(1, len(ledger.read_text(encoding="utf-8").splitlines()))

    def test_request_scope_blocks_recovery_but_allows_explicit_new_run(self):
        with TemporaryDirectory() as temp:
            ledger = Path(temp) / "ledger.jsonl"
            metadata = {"case_id": "case", "system_sha256": "a" * 64,
                "user_payload_sha256": "b" * 64, "token_budget": 100,
                "request_scope": "authorized-run-1"}
            operation = lambda *_: {"usage": {"prompt_tokens": "1", "completion_tokens": "1"}}
            first = RunBudget(1.0, ledger, "deepseek-v4-flash")
            first.call(operation, SimpleNamespace(max_tokens=100), "s", "u", 100, metadata)

            recovered = RunBudget(1.0, ledger, "deepseek-v4-flash")
            with self.assertRaises(DuplicateBudgetRequest):
                recovered.call(lambda *_: self.fail("recovery request reached provider"),
                    SimpleNamespace(max_tokens=100), "s", "u", 100, metadata)

            second = RunBudget(1.0, ledger, "deepseek-v4-flash")
            second.call(operation, SimpleNamespace(max_tokens=100), "s", "u", 100,
                {**metadata, "request_scope": "authorized-run-2"})
            rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(2, len(rows))
            self.assertNotEqual(rows[0]["request_key"], rows[1]["request_key"])

    def test_authorized_r3_report_cost_and_manifest_audit_match_committed_ledger(self):
        import hashlib

        root = Path(__file__).resolve().parents[1]
        report_path = root / "reports" / "op3-op2-three-case-run-2026-11-14-r3.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        audit = json.loads((root / "reports" /
            "op3-three-case-run-consistency-audit-r3-2026-11-14.json").read_text(encoding="utf-8"))
        manifest_path = root / "reports" / "op2-model-subset.json"
        ledger = [json.loads(line) for line in (root / "reports" / "api-cost-ledger.jsonl").read_text(
            encoding="utf-8").splitlines() if line.strip()]
        rows = [row for row in ledger if row.get("run_id") == report["run_id"]]
        requests = [row for row in rows if row.get("kind") in {
            "completed_request", "failed_request_worst_case"}]
        summary = next(row for row in rows if row.get("kind") == "run_summary")
        request_peak = round(sum(row.get("peak_rate_estimate_usd", row.get("reserve_usd", 0))
            for row in requests), 8)

        self.assertEqual("partial", report["evaluation_status"])
        self.assertEqual(0, report["strategy_summary"]["multi"]["completed_cases"])
        self.assertEqual(3, report["strategy_summary"]["multi"]["failed_cases"])
        self.assertEqual(audit["source_report"]["sha256"],
            hashlib.sha256(report_path.read_bytes()).hexdigest())
        self.assertEqual(report["frozen_dataset"]["spec_sha256"],
            hashlib.sha256(manifest_path.read_bytes()).hexdigest())
        self.assertEqual(4, len(requests))
        self.assertEqual(4, len({row["request_key"] for row in requests}))
        self.assertEqual(request_peak, summary["peak_rate_estimate_usd"])
        self.assertEqual(request_peak, report["budget"]["actual_run_peak_usd"])
        self.assertEqual(0.52119297, report["budget"]["cumulative_peak_usd"])
        self.assertFalse(audit["gold_sent"])
        self.assertFalse(audit["real_logs_or_data_sent"])

    def test_checkpoint_completion_append_is_idempotent_by_request_key(self):
        from scripts.evaluate_op2_frozen import _append_request_checkpoint

        with TemporaryDirectory() as temp:
            checkpoint = Path(temp) / "requests.jsonl"
            record = {"case_id": "case", "system_sha256": "a" * 64,
                "user_payload_sha256": "b" * 64, "token_budget": 100,
                "status": "completed", "response": {"usage": {"prompt_tokens": "bad"}}}
            lock = threading.Lock()
            _append_request_checkpoint(checkpoint, record, lock)
            _append_request_checkpoint(checkpoint, record, lock)
            self.assertEqual(1, len(checkpoint.read_text(encoding="utf-8").splitlines()))

    def test_run_reports_three_case_authorization_scope_consistently(self):
        import inspect
        from scripts.evaluate_op2_frozen import run as evaluation_run

        self.assertEqual("three_case_frozen_subset", AUTHORIZATION_SCOPE)
        self.assertEqual(2, inspect.getsource(evaluation_run).count("AUTHORIZATION_SCOPE"))

    def test_total_cap_check_accepts_float_ledger_and_decimal_reserve(self):
        from decimal import Decimal

        self.assertTrue(_total_cap_covers(0.49932072, Decimal("0.0230226"), Decimal("0.60")))
        self.assertFalse(_total_cap_covers(0.49932072, Decimal("0.12"), Decimal("0.60")))

    def test_per_run_reserve_blocks_before_call_even_when_project_cap_has_room(self):
        with TemporaryDirectory() as temp:
            ledger = Path(temp) / "cost-ledger.jsonl"
            ledger.write_text(json.dumps({"kind": "run_summary", "run_id": "prior",
                "peak_rate_estimate_usd": 0.49932072}) + "\n", encoding="utf-8")
            budget = RunBudget(0.60, ledger, "synthetic-model", run_limit_usd=0.0230226)
            called = []
            with self.assertRaises(BudgetLimitExceeded):
                budget.call(lambda *_: called.append(True), SimpleNamespace(max_tokens=512), "s" * 80_000, "u", 512)
            self.assertEqual([], called)
            self.assertLess(budget.prior_spent_usd, budget.limit_usd)
            self.assertEqual(0.0, budget.spent_usd)

    def test_preregistered_snapshots_and_shared_strategy_order_are_frozen(self):
        spec, cases = _load_frozen_cases()
        self.assertEqual(["rules", "single", "multi", "auto"], list(STRATEGIES))
        self.assertEqual(list(STRATEGIES), list(RUNNER_STRATEGIES))
        self.assertEqual(3, len(cases))
        self.assertEqual(3, len({case["snapshot_sha256"] for case in cases}))
        self.assertTrue(all(case["start"] < case["end"] for case in cases))
        self.assertEqual(spec["total_worst_case_usd"], 0.0460452)
        self.assertEqual(spec["calls_made"], 0)

    def test_live_selection_loads_all_manifest_hash_verified_cases(self):
        _spec, cases = _load_frozen_cases(set(FROZEN_LIVE_CASES))
        self.assertEqual(["normal_slow_sql", "missing_pool_evidence", "contradictory_payment"],
            [case["spec"]["id"] for case in cases])
        self.assertEqual(FROZEN_LIVE_CASES,
            {case["spec"]["id"]: case["snapshot_sha256"] for case in cases})

    def test_frozen_preflight_rejects_changed_registry_and_snapshot_path(self):
        import copy
        from scripts import evaluate_op2_frozen

        with patch("scripts.evaluate_op2_frozen.ALLOWED_SNAPSHOT_HASHES", {"unexpected.json": "a" * 64}):
            with self.assertRaisesRegex(ValueError, "allowlist differs"):
                _load_frozen_cases()

        spec, _cases = _load_frozen_cases()
        with TemporaryDirectory() as temp:
            altered = copy.deepcopy(spec)
            altered["cases"][0]["snapshot"] = "reports/../" + Path(altered["cases"][0]["snapshot"]).name
            path = Path(temp) / "subset.json"
            path.write_text(json.dumps(altered), encoding="utf-8")
            with patch("scripts.evaluate_op2_frozen.SUBSET_PATH", path):
                with self.assertRaisesRegex(ValueError, "outside allowlist"):
                    _load_frozen_cases()

    def test_live_run_requires_both_explicitly_authorized_case_ids(self):
        with TemporaryDirectory() as temp:
            with patch("scripts.evaluate_op2_frozen.load_project_env") as load_env:
                with self.assertRaisesRegex(ValueError, "every case in the hash-verified frozen manifest"):
                    run(Path(temp) / "new-report.json")
                load_env.assert_not_called()

    def test_runner_accepts_multi_only_and_rejects_duplicate_or_unknown_strategies(self):
        from scripts.evaluate_op2_frozen import _validate_strategy_selection

        _validate_strategy_selection(("multi",))
        with self.assertRaisesRegex(ValueError, "unsupported or empty"):
            _validate_strategy_selection(())
        with self.assertRaisesRegex(ValueError, "unsupported or empty"):
            _validate_strategy_selection(("not-a-strategy",))
        with self.assertRaisesRegex(ValueError, "duplicate"):
            _validate_strategy_selection(("multi", "multi"))

    def test_multi_only_hard_reserve_fits_current_project_ledger(self):
        from decimal import Decimal
        from scripts.evaluate_op2_frozen import CAP_USD, MAX_EXPLICIT_RUN_RESERVE_USD, _total_cap_covers

        latest_cumulative = Decimal("0.62304799")
        self.assertEqual(Decimal("2.37695201"), Decimal(str(CAP_USD)) - latest_cumulative)
        self.assertTrue(_total_cap_covers(float(latest_cumulative), MAX_EXPLICIT_RUN_RESERVE_USD,
            Decimal(str(CAP_USD))))
        self.assertEqual(Decimal("0.99304799"), latest_cumulative + MAX_EXPLICIT_RUN_RESERVE_USD)

    def test_blocked_replay_plan_cannot_authorize_paid_execution(self):
        from decimal import Decimal
        from scripts.evaluate_op2_frozen import AUTHORIZED_RETEST_PLAN, ROOT

        frozen, cases = _load_frozen_cases(set(FROZEN_LIVE_CASES))
        with self.assertRaisesRegex(ValueError, "differs from run id"):
            _validate_authorized_retest_plan(AUTHORIZED_RETEST_PLAN,
                ROOT / "reports/op3-multiagent-retest-2026-11-15-dbc4601c.json",
                "dbc4601c-992d-428b-8bc6-8d49fc59a27a", frozen, cases, RUNNER_STRATEGIES,
                Decimal("0.0230226"), _planned_requests(cases, RUNNER_STRATEGIES), 0.52152799)

    def test_prompt_allowlist_accepts_only_current_snapshot_records_without_gold(self):
        _spec, cases = _load_frozen_cases()
        records = {row["record_id"]: row for result in cases[0]["sources"].values()
            for row in result["records"]}
        row = next(iter(records.values()))
        source = row["source"]
        payload = {"allowed_causes": [{"id": cause, "title": title} for cause, title in CAUSES],
            "live_evidence_by_source": {name: [item for item in records.values() if item["source"] == name]
                for name in ("metrics", "logs", "traces", "deployments")}}
        _validate_prompt_payload("fixed policy prompt", json.dumps(payload), records)
        with self.assertRaisesRegex(ValueError, "labels are forbidden"):
            _validate_prompt_payload("fixed policy prompt", json.dumps({**payload, "truth": []}), records)
        bad_payload = {"source": source, "allowed_causes": sorted(cause for cause, _ in CAUSES),
            "records": [{**row, "record_id": "not-in-frozen-snapshot"}]}
        with self.assertRaisesRegex(ValueError, "outside the frozen snapshot"):
            _validate_prompt_payload("fixed policy prompt", json.dumps(bad_payload), records)

    def test_real_run_requires_explicit_execute_switch(self):
        with patch("sys.argv", ["evaluate_op2_frozen.py"]), self.assertRaises(SystemExit) as raised:
            main()
        self.assertEqual(2, raised.exception.code)

    def test_preflight_cli_runs_without_execute_and_redacts_private_values_in_subprocess(self):
        root = Path(__file__).resolve().parents[1]
        env_path = str(root.parent / "private" / ".env")
        fake_report = {"status": "preflight_passed", "run_id": "a977d04e-0ed0-4d49-9e8b-ef65bbd45d07",
            "started_at": "2026-12-03T04:00:00+00:00", "provider_preflight": {
            "balance_available": True, "balance_currencies_available": ["CNY"],
            "inference_preflight": "GET /models succeeded", "fresh": True,
            "account_balance": "private-balance-sentinel"},
            "frozen_dataset": {"case_count": 3, "spec_sha256": "a" * 64},
            "case_ids": ["normal_slow_sql", "missing_pool_evidence", "contradictory_payment"],
            "case_sha256": {"normal_slow_sql": "b" * 64,
                "missing_pool_evidence": "c" * 64, "contradictory_payment": "d" * 64},
            "strategies": ["rules", "single", "multi", "auto"],
            "max_run_reserve_usd": 0.37, "project_cap_usd": 3.0,
            "request_plan": {"max_provider_requests": 18},
            "snapshot_hashes_verified": True,
            "budget_gate": "passed", "budget": {"cumulative_worst_case_usd": 9876.54},
            "model": {"api_key": "private-key-sentinel"}}
        child = """
import json, sys
from pathlib import Path
import scripts.evaluate_op2_frozen as module
env_path = Path(sys.argv[1])
fake_report = json.loads(sys.argv[2])
def fake_run(*args, **kwargs):
    assert kwargs['env_file'] == env_path
    return fake_report
module.run = fake_run
sys.argv = ['evaluate_op2_frozen.py', '--preflight-only', '--case-ids',
    *sorted(module.FROZEN_LIVE_CASES), '--env-file', str(env_path)]
raise SystemExit(module.main())
"""
        result = subprocess.run([sys.executable, "-c", child, env_path, json.dumps(fake_report)],
            cwd=root, capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual(0, result.returncode, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual({"status": "preflight_passed", "run_id": "a977d04e-0ed0-4d49-9e8b-ef65bbd45d07",
            "observed_at": "2026-12-03T04:00:00+00:00", "balance_available": True,
            "cny_available": True, "model_list_ok": True, "fresh": True,
            "snapshot_hashes_verified": True, "case_count": 3,
            "case_ids": ["normal_slow_sql", "missing_pool_evidence", "contradictory_payment"],
            "snapshot_sha256": {"normal_slow_sql": "b" * 64,
                "missing_pool_evidence": "c" * 64, "contradictory_payment": "d" * 64},
            "dataset_spec_sha256": "a" * 64, "strategies": ["rules", "single", "multi", "auto"],
            "max_run_reserve_usd": 0.37, "project_cap_usd": 3.0,
            "max_provider_requests": 18, "budget_gate": "passed",
            "inference_calls": 0}, output)
        self.assertNotIn("private-balance-sentinel", result.stdout)
        self.assertNotIn("private-key-sentinel", result.stdout)
        self.assertNotIn("9876.54", result.stdout)

    def test_preflight_cli_failure_output_omits_exception_message_in_subprocess(self):
        root = Path(__file__).resolve().parents[1]
        child = """
import sys
import scripts.evaluate_op2_frozen as module
def fail_run(*args, **kwargs):
    raise RuntimeError('private-key-sentinel and balance detail')
module.run = fail_run
sys.argv = ['evaluate_op2_frozen.py', '--preflight-only', '--case-ids',
    *sorted(module.FROZEN_LIVE_CASES)]
raise SystemExit(module.main())
"""
        result = subprocess.run([sys.executable, "-c", child], cwd=root,
            capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual(2, result.returncode)
        self.assertEqual({"status": "blocked", "reason_type": "RuntimeError",
            "inference_calls": 0}, json.loads(result.stderr))
        self.assertNotIn("private-key-sentinel", result.stderr)

    def test_host_preflight_launcher_is_run_bound_and_never_enables_inference(self):
        root = Path(__file__).resolve().parents[1]
        launcher = (root / "scripts" / "run_op3_three_case_preflight.ps1").read_text(encoding="utf-8")
        self.assertIn("[Parameter(Mandatory = $true)][string]$PlanPath", launcher)
        self.assertIn("[Parameter(Mandatory = $true)][string]$ExpectedPlanSha256", launcher)
        self.assertIn("$ExpectedRunId = [string]$Plan.run_id", launcher)
        self.assertIn("$PlanHash -ne $ExpectedPlanSha256", launcher)
        self.assertIn("$Plan.scope.reserve_ceiling_usd", launcher)
        self.assertIn("--preflight-only", launcher)
        self.assertIn("$env:TEMP", launcher)
        self.assertIn("inference_calls = 0", launcher)
        self.assertNotIn("--execute", launcher)

    def test_fixed_report_remains_partial_and_does_not_claim_strategy_gain(self):
        from pathlib import Path
        report = json.loads((Path(__file__).resolve().parents[1] / "reports" /
            "op3-op2-subset-evaluation-fixed-2026-11-14.json").read_text(encoding="utf-8"))
        self.assertEqual("partial", report["evaluation_status"])
        self.assertEqual(0.0, report["budget"]["actual_run_peak_usd"])
        self.assertEqual({"rules": 3, "single": 2, "multi": 0, "auto": 2},
            {name: values["completed_cases"] for name, values in report["strategy_summary"].items()})
        self.assertTrue(any("PriorPaidResponseUnavailable" in reason
            for case in report["per_case"] for strategy in case["strategies"].values()
            for reason in strategy["failures"]))
        self.assertTrue(any("BudgetLimitExceeded" in reason
            for case in report["per_case"] for strategy in case["strategies"].values()
            for reason in strategy["failures"]))
        self.assertEqual(0, report["strategy_summary"]["multi"]["model_calls"])

    def test_partial_run_public_summary_counts_failed_cases_and_hides_ledger_history(self):
        root = Path(__file__).resolve().parents[1]
        audit_path = root / "reports" / "op3-multiagent-authorized-replay-summary-audit-c1c10951-2b5d-40aa-a9c0-7f2d31aff5ef.json"
        audit = json.loads(audit_path.read_text(encoding="utf-8"))
        self.assertEqual("partial", audit["evaluation_status"])
        self.assertEqual("df44a763fb8ea44762b8f97cf766d64414937a92be7c982d470a2d50807317bb",
            audit["source_report_sha256"])
        historical_scorer = subprocess.check_output(["git", "show",
            "f1fe72dffdc5948200c9a631eac0f45a8b060cf5:opspilot/strategy_eval.py"], cwd=root)
        self.assertEqual(hashlib.sha256(historical_scorer).hexdigest(), audit["scorer_sha256"])
        self.assertEqual(3, audit["case_count"])
        self.assertEqual(17, audit["provider_request_attempts"])
        self.assertEqual(18, audit["max_provider_requests"])
        self.assertEqual(0.01464531, audit["actual_run_cost_usd"])
        self.assertEqual(0.6, audit["project_cap_usd"])
        summary = audit["strategy_summary"]
        self.assertEqual({"rules": 1.0, "single": 2 / 3, "multi": 1 / 3, "auto": 2 / 3},
            {name: item["evaluation_coverage_rate"] for name, item in summary.items()})
        self.assertEqual({name: 1 / 3 for name in summary},
            {name: item["top1_rate"] for name, item in summary.items()})
        self.assertEqual(1.0, summary["multi"]["top1_rate_completed_only"])
        self.assertEqual([
            ("normal_slow_sql", "rules"),
            ("missing_pool_evidence", "single"),
            ("contradictory_payment", "single"),
        ], [(item["case_id"], item["selected_route"]) for item in audit["auto_routes"]])
        serialized = json.dumps(audit)
        for forbidden in ("cumulative_peak_usd", "prior_ledger_peak_usd", "prior_op3_subset_spend_usd",
                "remaining_usd", "unusable_prior_paid_prompt_keys", "balance_infos"):
            self.assertNotIn(forbidden, serialized)

    def test_frozen_response_audit_reuses_only_approved_hashes_at_zero_cost(self):
        root = Path(__file__).resolve().parents[1]
        audit = json.loads((root / "reports" /
            "op3-op2-response-audit-2026-11-14.json").read_text(encoding="utf-8"))
        _spec, cases = _load_frozen_cases()
        self.assertEqual(0, audit["new_model_calls"])
        self.assertEqual(0.0, audit["incremental_cost_usd"])
        self.assertEqual(6, audit["raw_provider_responses_available_in_checkpoint"])
        self.assertTrue(all(item["snapshot_matches_manifest"] for item in audit["cases"]))
        self.assertEqual([True, True, False], [item["authorization_hash_match"]
            for item in audit["cases"]])
        self.assertEqual("de76add2b1dc15e4da2207632d44c39c39ba813",
            audit["cases"][2]["user_authorization_reference"])
        self.assertEqual("de76add2b1dc15e4da2207632d44e5cfa4c849abe9a82604a34cfc49423ba813",
            audit["cases"][2]["local_snapshot_sha256"])
        self.assertEqual({case["spec"]["id"] for case in cases},
            {item["case_id"] for item in audit["cases"]})

    def test_live_evaluation_preflight_rejection_records_zero_egress_and_cost(self):
        from pathlib import Path
        audit = json.loads((Path(__file__).resolve().parents[1] / "reports" /
            "op3-op2-authorized-two-preflight-blocked-2026-11-14.json").read_text(encoding="utf-8"))
        self.assertEqual("blocked_before_request_egress", audit["status"])
        self.assertEqual(0, audit["execution"]["new_model_calls"])
        self.assertEqual(0.0, audit["execution"]["incremental_cost_usd"])
        self.assertFalse(audit["execution"]["request_command_process_started"])
        self.assertFalse(audit["provider_read_only_preflight"]["exact_configured_model_id_listed"])

    def test_offline_preflight_audit_binds_frozen_manifests_and_preserves_partial_result(self):
        root = Path(__file__).resolve().parents[1]
        audit = json.loads((root / "reports" /
            "op2-op3-offline-preflight-audit-2026-11-15.json").read_text(encoding="utf-8"))
        self.assertEqual([], validate_op_run_artifact(audit, is_new_run=True))
        self.assertEqual(3, len(audit["frozen_cases"]))
        self.assertTrue(all(item["snapshot_hash_match"] and item["snapshot_manifest_valid"]
            for item in audit["frozen_cases"]))
        self.assertTrue(audit["op2_readonly_regressions"]["passed"])
        self.assertEqual("partial", audit["op3_existing_evaluation"]["status"])
        self.assertEqual("blocked_before_request_egress", audit["op3_existing_preflight_failure"]["status"])
        self.assertEqual(0, audit["op3_existing_preflight_failure"]["new_model_calls"])
        self.assertEqual(0.0, audit["op3_existing_preflight_failure"]["incremental_cost_usd"])

    def test_prior_successful_payloads_are_loaded_by_stable_request_key(self):
        with TemporaryDirectory() as temp:
            report_path = Path(temp) / "prior.json"
            report_path.write_text(json.dumps({"request_payload_audit": [{
                "case_id": "synthetic_case", "system_sha256": "a" * 64,
                "user_payload_sha256": "b" * 64, "token_budget": 320, "status": "completed"}, {
                "case_id": "synthetic_case", "system_sha256": "c" * 64,
                "user_payload_sha256": "d" * 64, "token_budget": 320, "status": "failed_or_blocked"}]}), encoding="utf-8")

            completed, audit = _prior_completed_requests([report_path])

        self.assertEqual({("synthetic_case", "a" * 64, "b" * 64, 320)}, completed)
        self.assertEqual(2, len(audit))
        self.assertTrue(all(item["prior_report"] == "prior.json" for item in audit))

    def test_request_checkpoint_reuses_completed_response_and_fails_closed_on_pending(self):
        with TemporaryDirectory() as temp:
            checkpoint = Path(temp) / "requests.jsonl"
            base = {"case_id": "synthetic_case", "system_sha256": "a" * 64,
                "user_payload_sha256": "b" * 64, "token_budget": 320}
            checkpoint.write_text("\n".join(json.dumps(item) for item in [
                {**base, "status": "pending"},
                {**base, "status": "completed", "response": {"data": {"root_causes": []}, "usage": {}}},
                {**base, "status": "pending"},
            ]) + "\n", encoding="utf-8")

            responses, uncertain = _load_request_checkpoints(checkpoint)

        key = ("synthetic_case", "a" * 64, "b" * 64, 320)
        self.assertNotIn(key, responses)
        self.assertIn(key, uncertain)

    def test_completed_checkpoint_with_redacted_usage_is_not_reused(self):
        with TemporaryDirectory() as temp:
            checkpoint = Path(temp) / "requests.jsonl"
            key = {"case_id": "synthetic_case", "system_sha256": "a" * 64,
                "user_payload_sha256": "b" * 64, "token_budget": 320}
            response = {"data": {"hypotheses": [], "missing_data": []}, "usage": {
                "prompt_tokens": "[REDACTED]", "completion_tokens": "[REDACTED]",
                "total_tokens": "[REDACTED]", "prompt_tokens_details": "[REDACTED]"}}
            checkpoint.write_text(json.dumps({**key, "status": "completed", "response": response}) + "\n",
                encoding="utf-8")

            responses, uncertain = _load_request_checkpoints(checkpoint)

        request_key = ("synthetic_case", "a" * 64, "b" * 64, 320)
        self.assertNotIn(request_key, responses)
        self.assertIn(request_key, uncertain)
        with self.assertRaises(PriorPaidResponseUnavailable):
            _refuse_unavailable_paid_response(request_key, set(), uncertain)

    def test_authorized_paid_replay_requires_exact_allowlisted_prompt_key(self):
        key = ("case-a", "a" * 64, "b" * 64, 320)
        same_case_different_prompt = ("case-a", "a" * 64, "c" * 64, 320)
        self.assertTrue(_check_prior_paid_replay_key(key, {key}, {key}))
        self.assertFalse(_check_prior_paid_replay_key(key, set(), set()))
        with self.assertRaisesRegex(ValueError, "outside the exact authorized replay key list"):
            _check_prior_paid_replay_key(key, {key}, {same_case_different_prompt})

    def test_checkpoint_usage_requires_consistent_total_before_reuse(self):
        from scripts.evaluate_op2_frozen import _checkpoint_response_has_usable_usage

        response = {"data": {"hypotheses": []}, "usage": {
            "prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}}
        self.assertTrue(_checkpoint_response_has_usable_usage(response))
        response["usage"]["total_tokens"] = 14
        self.assertFalse(_checkpoint_response_has_usable_usage(response))

    def test_completed_checkpoint_can_be_reused_without_new_request(self):
        with TemporaryDirectory() as temp:
            checkpoint = Path(temp) / "requests.jsonl"
            response = {"data": {"root_causes": ["example"]}, "usage": {
                "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
            checkpoint.write_text(json.dumps({"case_id": "synthetic_case", "system_sha256": "a" * 64,
                "user_payload_sha256": "b" * 64, "token_budget": 320,
                "status": "completed", "response": response}) + "\n", encoding="utf-8")

            responses, uncertain = _load_request_checkpoints(checkpoint)

        key = ("synthetic_case", "a" * 64, "b" * 64, 320)
        self.assertEqual(response, responses[key])
        self.assertNotIn(key, uncertain)

    def test_completed_checkpoint_in_later_source_overrides_an_older_pending_entry(self):
        with TemporaryDirectory() as temp:
            older = Path(temp) / "older.jsonl"
            newer = Path(temp) / "newer.jsonl"
            base = {"case_id": "synthetic_case", "system_sha256": "a" * 64,
                "user_payload_sha256": "b" * 64, "token_budget": 320}
            older.write_text(json.dumps({**base, "status": "pending"}) + "\n", encoding="utf-8")
            response = {"data": {"root_causes": ["example"]}, "usage": {
                "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
            newer.write_text(json.dumps({**base, "status": "completed", "response": response}) + "\n",
                encoding="utf-8")

            responses, uncertain = _load_request_checkpoints([older, newer])

        key = ("synthetic_case", "a" * 64, "b" * 64, 320)
        self.assertEqual(response, responses[key])
        self.assertNotIn(key, uncertain)

    def test_subset_spend_includes_checkpointed_run_missing_summary(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            ledger = root / "api-cost-ledger.jsonl"
            checkpoint = root / "op3-op2-subset-evaluation-resume.requests.jsonl"
            ledger.write_text(json.dumps({"kind": "completed_request", "run_id": "interrupted",
                "run_peak_estimate_usd": 0.004}) + "\n", encoding="utf-8")
            checkpoint.write_text(json.dumps({"run_id": "interrupted", "status": "completed"}) + "\n",
                encoding="utf-8")

            spend = _prior_subset_spend(ledger)

        self.assertEqual(0.004, float(spend))

    def test_existing_report_is_never_overwritten_before_preflight(self):
        with TemporaryDirectory() as temp:
            output = Path(temp) / "existing.json"
            output.write_text("keep", encoding="utf-8")
            with patch("scripts.evaluate_op2_frozen.load_project_env") as load_env:
                with self.assertRaises(FileExistsError):
                    run(output)
                load_env.assert_not_called()

    def test_latest_three_case_preflight_blocked_before_inference(self):
        root = Path(__file__).resolve().parents[1]
        report = json.loads((root / "reports" /
            "op3-three-case-preflight-blocked-2026-11-14.json").read_text(encoding="utf-8"))
        self.assertEqual(3, report["frozen_dataset"]["case_count"])
        self.assertTrue(all(case["hash_match"] for case in report["frozen_dataset"]["cases"]))
        self.assertTrue(report["budget"]["within_total_cap"])
        self.assertEqual(0, report["execution"]["model_calls"])
        self.assertFalse(report["execution"]["inference_requests_started"])
        self.assertEqual("blocked_before_inference", report["evaluation_status"])

    def test_three_case_run_failure_audit_preserves_partial_counts(self):
        root = Path(__file__).resolve().parents[1]
        audit = json.loads((root / "reports" /
            "op3-three-case-run-failure-audit-2026-11-14.json").read_text(encoding="utf-8"))
        self.assertEqual("partial", audit["original_evaluation_status"])
        self.assertEqual({"rules": 3, "single": 2, "multi": 0, "auto": 2}, audit["completed_cases"])
        self.assertEqual(2, audit["multi_value_error_cases"])
        self.assertEqual("blocked_by_per_run_reserve", audit["budget_stop_classification"])
        self.assertFalse(audit["original_report_modified"])


if __name__ == "__main__":
    unittest.main()

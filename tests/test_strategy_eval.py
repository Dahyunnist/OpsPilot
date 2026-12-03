from __future__ import annotations

import json
import threading
import unittest
from pathlib import Path

from opspilot.strategy_eval import (STRATEGIES, evaluate_snapshot, failure_outcome_counts,
    score_case, summarize_cases, _rules_prediction)
from opspilot.model_client import ModelError, redact
from scripts.evaluate_agents import BudgetLimitExceeded
from unittest.mock import patch


START = "2026-10-23T10:00:00Z"
END = "2026-10-23T10:10:00Z"


class FakeChatModel:
    model = "deepseek-v4-flash"
    max_tokens = 1024

    def __init__(self) -> None:
        self.calls = []

    def complete(self, system: str, user: str, _budget: int) -> dict:
        payload = json.loads(user)
        self.calls.append((system, payload))
        if system.startswith("You are an independent "):
            source = next(name for name in ("metrics", "logs", "traces", "deployments") if f"independent {name} telemetry expert" in system)
            record_id = next(row["record_id"] for row in payload["records"])
            result = {"hypotheses": [{"id": "database_pool_exhaustion", "evidence_ids": [record_id], "reason": "source signal"}]}
        else:
            result = {"root_causes": ["database_pool_exhaustion"],
                "evidence_by_root": {"database_pool_exhaustion": ["m1", "l1"]}, "uncertainty": "none"}
        return {"data": result, "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
            "prompt_tokens_details": {"cached_tokens": 0}}}


def rec(source: str, record_id: str, timestamp: str, service: str, attrs: dict, raw: dict | None = None) -> dict:
    return {"source": source, "record_id": record_id, "timestamp": timestamp, "service": service,
        "trace_id": None, "attributes": attrs, "raw": raw or {}}


class StrategyEvaluationTests(unittest.TestCase):
    def test_rules_evidence_ids_include_only_root_support_and_respect_bounds(self) -> None:
        live_report = {
            "root_causes": ["slow_database_query", "database_pool_exhaustion"],
            "hypotheses": [
                {"id": "slow_database_query", "support": [
                    {"record_id": "trace-1"}, {"record_id": "metric-1"}, {"record_id": "trace-1"},
                ]},
                {"id": "database_pool_exhaustion", "support": [
                    {"record_id": f"pool-{index}"} for index in range(10)
                ]},
                {"id": "unpredicted_cause", "support": [{"record_id": "unrelated"}]},
            ],
            "evidence_refs": [{"record_id": "unrelated"}],
            "status": "concluded",
        }

        prediction = _rules_prediction(live_report)

        self.assertEqual(["trace-1", "metric-1"], prediction["evidence_by_root"]["slow_database_query"])
        self.assertEqual(8, len(prediction["evidence_by_root"]["database_pool_exhaustion"]))
        self.assertEqual(10, len(prediction["evidence_ids"]))
        self.assertNotIn("unrelated", prediction["evidence_ids"])

    def snapshot(self) -> dict:
        return {
            "metrics": {"records": [
                rec("metrics", "m0", "2026-10-23T10:01:00Z", "orders", {"name": "opspilot_http_errors_total", "version": "v1", "value": 0}),
                rec("metrics", "m1", "2026-10-23T10:09:00Z", "orders", {"name": "opspilot_http_errors_total", "version": "v1", "value": 2}),
            ]},
            "logs": {"records": [rec("logs", "l1", "2026-10-23T10:05:00Z", "orders", {},
                {"message": "database sessions remain occupied", "timestamp": "2026-10-23T10:05:00Z", "attributes": {}})]},
            "traces": {"records": []}, "deployments": {"records": []},
        }

    def test_four_strategies_use_one_snapshot_and_ground_model_claims(self) -> None:
        model = FakeChatModel()

        def gate(operation, instance, system, user, budget):
            return operation(instance, system, user, budget)

        report = evaluate_snapshot("lab-pool-01", START, END, self.snapshot(), model, gate)
        report = score_case(report, ["database_pool_exhaustion"], {"m1", "l1"})
        self.assertEqual(set(report["strategies"]), set(STRATEGIES))
        self.assertEqual(len({report["snapshot_sha256"]}), 1)
        self.assertEqual(report["strategies"]["rules"]["metrics"]["exact_root_set"], True)
        self.assertEqual(report["strategies"]["single"]["metrics"]["exact_root_set"], True)
        self.assertEqual(report["strategies"]["multi"]["metrics"]["exact_root_set"], True)
        self.assertEqual(report["strategies"]["single"]["model_calls"], 1)
        self.assertEqual(report["strategies"]["multi"]["model_calls"], 3)
        self.assertEqual(report["strategies"]["auto"]["model_calls"], 0)
        self.assertGreater(report["strategies"]["multi"]["provider_rate_estimate_usd"], 0)
        self.assertTrue(all("lab-pool-01" not in json.dumps(call[1]) for call in model.calls))

    def test_multi_adjudicator_receives_allowlisted_candidates_and_cited_records(self) -> None:
        model = FakeChatModel()
        gate = lambda operation, instance, system, user, budget: operation(
            instance, system, user, budget
        )

        evaluate_snapshot("lab-pool-01", START, END, self.snapshot(), model, gate, ("multi",))

        _, payload = next(call for call in model.calls
                          if call[0].startswith("You are an adversarial incident adjudicator"))
        self.assertEqual(
            {"database_pool_exhaustion"},
            {row["id"] for row in payload["admissible_candidates"]},
        )
        catalog = {row["record_id"]: row for row in payload["evidence_catalog"]}
        self.assertEqual({"m0", "m1", "l1"}, set(catalog))
        self.assertEqual("metrics", catalog["m1"]["source"])
        self.assertEqual("logs", catalog["l1"]["source"])
        self.assertNotIn("truth", payload)

    def test_ungrounded_or_single_source_model_claim_is_withheld(self) -> None:
        class GuessModel(FakeChatModel):
            def complete(self, system: str, user: str, _budget: int) -> dict:
                if system.startswith("You are an independent "):
                    return {"data": {"hypotheses": []}, "usage": {}}
                return {"data": {"root_causes": ["slow_database_query"],
                    "evidence_by_root": {"slow_database_query": ["invented-ref"]}}, "usage": {}}

        report = evaluate_snapshot("lab-pool-01", START, END, self.snapshot(), GuessModel(),
            lambda operation, instance, system, user, budget: operation(instance, system, user, budget), ("single",))
        self.assertEqual(report["strategies"]["single"]["prediction"]["root_causes"], [])
        self.assertEqual(report["strategies"]["single"]["prediction"]["withheld_claims"], ["slow_database_query"])

    def test_malformed_usage_metadata_fails_strategy_and_uses_peak_reserve(self) -> None:
        class MalformedUsageModel(FakeChatModel):
            def complete(self, system: str, user: str, budget: int) -> dict:
                response = super().complete(system, user, budget)
                response["usage"] = {"prompt_tokens": "invalid", "completion_tokens": None,
                    "total_tokens": "n/a", "prompt_tokens_details": "not-json"}
                return response

        model = MalformedUsageModel()
        report = evaluate_snapshot("lab-pool-01", START, END, self.snapshot(), model,
            lambda operation, instance, system, user, budget: operation(instance, system, user, budget),
            ("multi",))
        self.assertEqual("failed", report["strategies"]["multi"]["evaluation_status"])
        self.assertIn("provider_usage:prompt_tokens", report["strategies"]["multi"]["failures"])
        self.assertEqual(len(model.calls), report["strategies"]["multi"]["model_calls"])
        self.assertGreaterEqual(report["strategies"]["multi"]["model_calls"], 1)
        self.assertGreater(report["strategies"]["multi"]["provider_rate_estimate_usd"], 0)

    def test_redacted_checkpoint_usage_fails_before_multi_adjudication(self) -> None:
        class RedactedCheckpointModel(FakeChatModel):
            def complete(self, system: str, user: str, budget: int) -> dict:
                response = super().complete(system, user, budget)
                response["usage"] = {"prompt_tokens": "[REDACTED]", "completion_tokens": "[REDACTED]",
                    "total_tokens": "[REDACTED]", "prompt_tokens_details": {"cached_tokens": "[REDACTED]"}}
                return response

        model = RedactedCheckpointModel()
        report = evaluate_snapshot("lab-pool-01", START, END, self.snapshot(), model,
            lambda operation, instance, system, user, budget: operation(instance, system, user, budget), ("multi",))
        multi = report["strategies"]["multi"]
        self.assertEqual("failed", multi["evaluation_status"])
        self.assertEqual(["provider_usage:prompt_tokens", "provider_usage:prompt_tokens"],
            sorted(multi["failures"]))
        self.assertEqual(2, len(model.calls))
        self.assertFalse(any(system.startswith("You are an adversarial incident adjudicator")
            for system, _payload in model.calls))

    def test_redaction_preserves_numeric_provider_usage_only(self) -> None:
        value = {"usage": {"prompt_tokens": "12", "completion_tokens": 3, "total_tokens": "15",
            "prompt_tokens_details": {"cached_tokens": "4"}}, "api_token": 123}
        redacted = redact(value)
        self.assertEqual("12", redacted["usage"]["prompt_tokens"])
        self.assertEqual("4", redacted["usage"]["prompt_tokens_details"]["cached_tokens"])
        self.assertEqual("[REDACTED]", redacted["api_token"])

    def test_redaction_preserves_frozen_record_ids_but_still_masks_phone_numbers(self) -> None:
        references = ["metrics:f3df38791134e3fc86db", "2e18842b-6dcf-4236-a60a-304537970dd1"]
        value = {"all_evidence_ids": references,
            "evidence_by_root": {"slow_database_query": references},
            "comment": "Call +1 202 555 0188", "api_token": "secret-value"}

        redacted = redact(value)

        self.assertEqual(references, redacted["all_evidence_ids"])
        self.assertEqual(references, redacted["evidence_by_root"]["slow_database_query"])
        self.assertNotIn("202 555 0188", redacted["comment"])
        self.assertEqual("[REDACTED]", redacted["api_token"])

    def test_multi_synthetic_experts_merge_conflict_adjudicate_and_score(self) -> None:
        class ConflictModel(FakeChatModel):
            def complete(self, system: str, user: str, budget: int) -> dict:
                payload = json.loads(user)
                if system.startswith("You are an independent metrics"):
                    response = {"hypotheses": [{"id": "database_pool_exhaustion",
                        "evidence_ids": ["m1", "invented-metrics"], "reason": "metrics signal"}]}
                elif system.startswith("You are an independent logs"):
                    response = {"hypotheses": [{"id": "slow_database_query",
                        "evidence_ids": ["l1", "invented-logs"], "reason": "logs signal"}]}
                elif system.startswith("You are an adversarial incident adjudicator"):
                    self.adjudication_payload = payload
                    response = {"root_causes": ["database_pool_exhaustion"],
                        "evidence_by_root": {"database_pool_exhaustion": ["m1", "l1"]},
                        "uncertainty": "experts disagree; cross-source support retained"}
                else:
                    raise AssertionError("unexpected model role")
                self.calls.append((system, payload))
                return {"data": response, "usage": {"prompt_tokens": 100, "completion_tokens": 20,
                    "total_tokens": 120, "prompt_tokens_details": {"cached_tokens": 0}}}

        model = ConflictModel()
        report = evaluate_snapshot("synthetic-conflict", START, END, self.snapshot(), model,
            lambda operation, instance, system, user, budget: operation(instance, system, user, budget), ("multi",))
        scored = score_case(report, ["database_pool_exhaustion"], {"m1", "l1"})["strategies"]["multi"]
        experts = model.adjudication_payload["experts"]
        by_source = {item["source"]: item for item in experts}
        self.assertEqual({"metrics", "logs"}, set(by_source))
        self.assertEqual("database_pool_exhaustion", by_source["metrics"]["hypotheses"][0]["id"])
        self.assertEqual("slow_database_query", by_source["logs"]["hypotheses"][0]["id"])
        self.assertEqual(["m1"], by_source["metrics"]["hypotheses"][0]["evidence_ids"])
        self.assertEqual(["l1"], by_source["logs"]["hypotheses"][0]["evidence_ids"])
        self.assertEqual(3, len(model.calls))
        self.assertEqual("complete", scored["evaluation_status"])
        self.assertEqual(["database_pool_exhaustion"], scored["prediction"]["root_causes"])
        self.assertTrue(scored["metrics"]["exact_root_set"])
        self.assertEqual(1.0, scored["metrics"]["evidence_precision"])
        self.assertEqual(1.0, scored["metrics"]["evidence_recall"])

    def test_rules_single_and_multi_abstain_on_missing_and_conflicted_evidence_with_local_fake(self) -> None:
        root = Path(__file__).resolve().parents[1]

        def frozen_snapshot(filename: str):
            data = json.loads((root / "reports" / filename).read_text(encoding="utf-8-sig"))
            source_results = {source: data[source] for source in ("metrics", "logs", "traces", "deployments")}
            query = source_results["metrics"]["query"]
            return source_results, query["start"], query["end"]

        cases = []
        missing, missing_start, missing_end = frozen_snapshot("op2-missing_pool_evidence-snapshot.json")
        missing_report = evaluate_snapshot("offline-missing-evidence", missing_start, missing_end,
            missing, strategies=("rules",))
        missing_hypothesis = next(item for item in missing_report["rules_diagnostic"]["hypotheses"]
            if item["id"] == "database_pool_exhaustion")
        cases.append(("missing", missing, missing_start, missing_end, "database_pool_exhaustion",
            [missing_hypothesis["support"][0]["record_id"], missing_hypothesis["against"][0]["record_id"]]))

        conflict, conflict_start, conflict_end = frozen_snapshot("op2-contradictory_payment-snapshot.json")
        conflict_report = evaluate_snapshot("offline-conflicting-evidence", conflict_start, conflict_end,
            conflict, strategies=("rules",))
        conflict_hypothesis = next(item for item in conflict_report["rules_diagnostic"]["hypotheses"]
            if item["id"] == "payment_dependency_timeout")
        cases.append(("conflict", conflict, conflict_start, conflict_end, "payment_dependency_timeout",
            [item["record_id"] for item in conflict_hypothesis["support"]]))

        class DeterministicAdversarialFake:
            model = "deterministic-offline-fixture"
            max_tokens = 1024

            def __init__(self, cause: str, refs: list[str]):
                self.cause = cause
                self.refs = refs
                self.calls = 0

            def complete(self, system: str, user: str, _budget: int) -> dict:
                self.calls += 1
                payload = json.loads(user)
                if system.startswith("You are an independent "):
                    response = {"hypotheses": [{"id": self.cause,
                        "evidence_ids": [row["record_id"] for row in payload["records"]],
                        "reason": "deliberately overclaims from this source"}], "missing_data": []}
                else:
                    response = {"root_causes": [self.cause],
                        "evidence_by_root": {self.cause: self.refs}, "uncertainty": "fixture insists despite missing or conflicting evidence"}
                return {"data": response, "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                    "total_tokens": 2, "prompt_tokens_details": {"cached_tokens": 0}}}

        def no_network_gate(operation, instance, system, user, budget):
            return operation(instance, system, user, budget)

        for name, snapshot, start, end, cause, refs in cases:
            with self.subTest(evidence=name):
                model = DeterministicAdversarialFake(cause, refs)
                report = evaluate_snapshot(f"offline-{name}", start, end, snapshot, model, no_network_gate,
                    ("rules", "single", "multi"))
                self.assertEqual([], report["strategies"]["rules"]["prediction"]["root_causes"])
                self.assertEqual("insufficient_evidence", report["strategies"]["rules"]["prediction"]["status"])
                for strategy in ("single", "multi"):
                    prediction = report["strategies"][strategy]["prediction"]
                    self.assertEqual([], prediction["root_causes"], (name, strategy))
                    self.assertEqual("insufficient_evidence", prediction["status"], (name, strategy))
                    self.assertEqual([cause], prediction["withheld_claims"], (name, strategy))
                self.assertGreater(model.calls, 0)

    def test_multi_failure_falls_back_to_rules_and_is_not_scored_as_multi_success(self) -> None:
        class OneExpertFails(FakeChatModel):
            def complete(self, system: str, user: str, budget: int) -> dict:
                if "independent metrics telemetry expert" in system:
                    raise ModelError("model request failed: HTTP 503", category="provider_http", code=503, retryable=True)
                return super().complete(system, user, budget)

        model = OneExpertFails()
        report = evaluate_snapshot("lab-pool-01", START, END, self.snapshot(), model,
            lambda operation, instance, system, user, budget: operation(instance, system, user, budget), ("multi",))
        report = score_case(report, ["database_pool_exhaustion"], {"m1", "l1"})
        multi = report["strategies"]["multi"]
        self.assertEqual(multi["failures"], ["provider_http:503"])
        self.assertEqual(multi["error_trace"], [{"category": "provider_http", "code": 503,
            "retryable": True, "http_status": 503}])
        self.assertEqual(multi["fallback_route"], "rules")
        self.assertEqual(multi["prediction"]["root_causes"], ["database_pool_exhaustion"])
        self.assertEqual(multi["model_calls"], 2)
        self.assertIsNone(multi["metrics"]["exact_root_set"])
        self.assertEqual(len(model.calls), 1)

    def test_adjudicator_failure_falls_back_without_claiming_multi_success(self) -> None:
        class AdjudicatorFails(FakeChatModel):
            def complete(self, system: str, user: str, budget: int) -> dict:
                if system.startswith("You are an adversarial incident adjudicator"):
                    raise ModelError("model returned invalid JSON (finish=length)", category="response_schema",
                        code="invalid_json_content")
                return super().complete(system, user, budget)

        model = AdjudicatorFails()
        report = evaluate_snapshot("lab-pool-01", START, END, self.snapshot(), model,
            lambda operation, instance, system, user, budget: operation(instance, system, user, budget), ("multi",))
        report = score_case(report, ["database_pool_exhaustion"], {"m1", "l1"})
        multi = report["strategies"]["multi"]
        self.assertEqual(multi["failures"], ["response_schema:invalid_json_content"])
        self.assertEqual(multi["error_trace"][0]["code"], "invalid_json_content")
        self.assertEqual(multi["fallback_route"], "rules")
        self.assertEqual(multi["evaluation_status"], "failed")
        self.assertEqual(multi["prediction"]["root_causes"], ["database_pool_exhaustion"])
        self.assertEqual(multi["model_calls"], 3)
        self.assertIsNone(multi["metrics"]["exact_root_set"])
        self.assertEqual(len(model.calls), 2)

    def test_truncated_specialists_get_one_budgeted_retry_then_fallback(self) -> None:
        class TruncatedExperts(FakeChatModel):
            def complete(self, system: str, user: str, budget: int) -> dict:
                if system.startswith("You are an independent "):
                    raise ModelError("truncated", category="response_schema", code="truncated_json",
                        retryable=True, finish_reason="length", completion_tokens=budget,
                        completion_token_budget=budget)
                return super().complete(system, user, budget)

        model = TruncatedExperts()
        budgets = []

        def gate(operation, instance, system, user, budget):
            budgets.append(budget)
            return operation(instance, system, user, budget)

        report = evaluate_snapshot("lab-pool-01", START, END, self.snapshot(), model, gate, ("multi",))
        multi = report["strategies"]["multi"]
        self.assertEqual(sorted(budgets), [512, 512, 1024, 1024])
        self.assertEqual(multi["model_calls"], 4)
        self.assertEqual(multi["fallback_route"], "rules")
        self.assertEqual(multi["evaluation_status"], "failed")
        self.assertTrue(all(trace["code"] == "truncated_json" for trace in multi["error_trace"]))

    def test_explicit_no_retry_sends_one_attempt_for_truncated_response(self) -> None:
        from opspilot.strategy_eval import _model_complete

        calls = []

        def gate(operation, instance, system, user, budget):
            calls.append(budget)
            raise ModelError("truncated", category="response_schema", code="truncated_json",
                retryable=True, finish_reason="length", completion_tokens=budget,
                completion_token_budget=budget)

        with self.assertRaisesRegex(ModelError, "truncated"):
            _model_complete(FakeChatModel(), gate, "policy", {"evidence": []}, 320,
                retry_truncated=False)
        self.assertEqual([320], calls)

    def test_single_truncation_recovers_once_without_fallback(self) -> None:
        class TruncateOnce(FakeChatModel):
            def __init__(self):
                super().__init__()
                self.truncated = set()

            def complete(self, system: str, user: str, budget: int) -> dict:
                if system.startswith("You are an independent ") and "metrics" not in self.truncated:
                    self.truncated.add("metrics")
                    raise ModelError("truncated", category="response_schema", code="truncated_json",
                        retryable=True, finish_reason="length", completion_tokens=budget,
                        completion_token_budget=budget)
                return super().complete(system, user, budget)

        model = TruncateOnce()
        budgets = []
        lock = threading.Lock()

        def gate(operation, instance, system, user, budget):
            with lock:
                budgets.append(budget)
            return operation(instance, system, user, budget)

        report = evaluate_snapshot("lab-pool-01", START, END, self.snapshot(), model, gate, ("multi",))
        multi = report["strategies"]["multi"]
        self.assertEqual(sorted(budgets), [512, 512, 512, 1024])
        self.assertEqual(multi["model_calls"], 4)
        self.assertEqual(multi["evaluation_status"], "complete")
        self.assertIsNone(multi["fallback_route"])

    def test_retry_budget_exhaustion_stops_before_call_and_falls_back(self) -> None:
        class TruncateExperts(FakeChatModel):
            def complete(self, system: str, user: str, budget: int) -> dict:
                if system.startswith("You are an independent "):
                    raise ModelError("truncated", category="response_schema", code="truncated_json",
                        retryable=True, finish_reason="length", completion_tokens=budget,
                        completion_token_budget=budget)
                return super().complete(system, user, budget)

        model = TruncateExperts()
        retries_denied = []
        lock = threading.Lock()

        def gate(operation, instance, system, user, budget):
            if budget > 512:
                with lock:
                    retries_denied.append(budget)
                raise BudgetLimitExceeded("ledger cap")
            return operation(instance, system, user, budget)

        report = evaluate_snapshot("lab-pool-01", START, END, self.snapshot(), model, gate, ("multi",))
        multi = report["strategies"]["multi"]
        self.assertEqual(retries_denied, [1024, 1024])
        self.assertEqual(multi["model_calls"], 2)
        self.assertEqual(multi["fallback_route"], "rules")
        self.assertEqual(multi["evaluation_status"], "failed")
        self.assertEqual(multi["failures"], ["BudgetLimitExceeded", "BudgetLimitExceeded"])

    def test_auto_single_route_budget_exhaustion_falls_back_to_rules_without_call(self) -> None:
        model = FakeChatModel()

        def exhausted_gate(*_args):
            raise BudgetLimitExceeded("ledger cap")

        empty_snapshot = {source: {"records": []} for source in ("metrics", "logs", "traces", "deployments")}
        with patch("opspilot.strategy_eval._auto_route", return_value="single"):
            report = evaluate_snapshot("synthetic-budget-case", START, END, empty_snapshot, model,
                exhausted_gate, ("auto",))
        auto = report["strategies"]["auto"]
        self.assertEqual("single", auto["selected_route"])
        self.assertEqual("rules", auto["fallback_route"])
        self.assertEqual([], auto["prediction"]["root_causes"])
        self.assertEqual("insufficient_evidence", auto["prediction"]["status"])
        self.assertEqual(0, auto["model_calls"])
        self.assertEqual(0.0, auto["provider_rate_estimate_usd"])

    def test_summary_counts_failed_cases_in_overall_rates(self) -> None:
        def row(*, failed: bool, exact: bool, duration: int) -> dict:
            return {"duration_ms": duration, "model_calls": 1, "provider_rate_estimate_usd": 0.1,
                "failures": ["ModelError"] if failed else [], "evaluation_status": "failed" if failed else "complete",
                "metrics": {"exact_root_set": exact, "top1": exact, "top3_recall": 1.0,
                    "false_positives": 0, "evidence_true_positive": 1, "evidence_predicted": 1, "evidence_gold": 1}}

        summary = summarize_cases([
            {"case_id": "complete", "strategies": {"multi": row(failed=False, exact=True, duration=100)}},
            {"case_id": "partial", "strategies": {"multi": row(failed=True, exact=True, duration=900)}},
        ])
        self.assertEqual(summary["multi"]["cases"], 2)
        self.assertEqual(summary["multi"]["completed_cases"], 1)
        self.assertEqual(summary["multi"]["failed_cases"], 1)
        self.assertEqual(summary["multi"]["exact_root_set_successes"], 1)
        self.assertEqual(summary["multi"]["evaluation_coverage_rate"], 0.5)
        self.assertEqual(summary["multi"]["exact_root_set_rate"], 0.5)
        self.assertEqual(summary["multi"]["top1_rate"], 0.5)
        self.assertEqual(summary["multi"]["top1_rate_completed_only"], 1.0)
        self.assertEqual(summary["multi"]["mean_top3_recall"], 0.5)
        self.assertEqual(summary["multi"]["mean_top3_recall_completed_only"], 1.0)
        self.assertEqual(summary["multi"]["performance_metric_denominator"],
            "all cases; failed cases score zero")
        self.assertEqual(summary["multi"]["p95_latency_ms"], 100)
        self.assertEqual(summary["multi"]["failures"][0]["case_id"], "partial")

        failed_only = summarize_cases([
            {"case_id": "partial", "strategies": {"multi": row(failed=True, exact=True, duration=900)}}])
        self.assertEqual(failed_only["multi"]["completed_cases"], 0)
        self.assertEqual(failed_only["multi"]["exact_root_set_successes"], 0)
        self.assertEqual(failed_only["multi"]["evaluation_coverage_rate"], 0.0)
        self.assertEqual(failed_only["multi"]["exact_root_set_rate"], 0.0)
        self.assertEqual(failed_only["multi"]["top1_rate"], 0.0)
        self.assertIsNone(failed_only["multi"]["top1_rate_completed_only"])
        self.assertEqual(failed_only["multi"]["mean_top3_recall"], 0.0)
        self.assertIsNone(failed_only["multi"]["p95_latency_ms"])

    def test_summary_reports_cost_per_exact_success_and_p95(self) -> None:
        first = {"case_id": "a", "strategies": {"rules": {"duration_ms": 100, "model_calls": 0,
            "provider_rate_estimate_usd": 0, "failures": [], "metrics": {"exact_root_set": True, "top1": True,
                "top3_recall": 1, "false_positives": 0, "evidence_true_positive": 1, "evidence_predicted": 1, "evidence_gold": 1}}}}
        second = {"case_id": "b", "strategies": {"rules": {"duration_ms": 300, "model_calls": 0,
            "provider_rate_estimate_usd": 0, "failures": ["RuntimeError"], "metrics": {"exact_root_set": False, "top1": False,
                "top3_recall": 0, "false_positives": 1, "evidence_true_positive": 0, "evidence_predicted": 0, "evidence_gold": 1}}}}
        summary = summarize_cases([first, second])
        self.assertEqual(summary["rules"]["exact_root_set_successes"], 1)
        self.assertEqual(summary["rules"]["p95_latency_ms"], 100)
        self.assertEqual(summary["rules"]["completed_cases"], 1)
        self.assertEqual(summary["rules"]["failed_cases"], 1)
        self.assertEqual(summary["rules"]["failures"][0]["case_id"], "b")

    def test_failure_outcome_counter_uses_same_trace_rule_for_every_strategy(self) -> None:
        traces = [
            {"category": "transport_timeout", "retryable": True},
            {"event": "a2a_protocol", "method": "tasks/cancel", "state": "canceled"},
        ]
        counts = failure_outcome_counts(traces)
        self.assertEqual({"timeouts": 1, "cancellations": 1}, counts)
        cases = [{"case_id": "probe", "strategies": {
            strategy: {"duration_ms": 0, "model_calls": 0, "provider_rate_estimate_usd": 0,
                "failures": [], "error_trace": traces, "failure_outcomes": counts,
                "metrics": {"exact_root_set": False, "top1": False, "top3_recall": 0.0,
                    "false_positives": 0, "evidence_true_positive": 0,
                    "evidence_predicted": 0, "evidence_gold": 0}}
            for strategy in STRATEGIES}}]
        summary = summarize_cases(cases)
        self.assertEqual({"timeouts": 1, "cancellations": 1},
            {strategy: summary[strategy]["failure_outcomes"] for strategy in STRATEGIES}["rules"])
        for strategy in STRATEGIES:
            self.assertEqual(counts, summary[strategy]["failure_outcomes"])

    def test_fake_timeout_is_counted_without_provider_call(self) -> None:
        model = FakeChatModel()

        def timeout_gate(_operation, _instance, _system, _user, _budget):
            raise ModelError("injected offline timeout", category="transport_timeout", retryable=True)

        report = evaluate_snapshot("offline-timeout", START, END, self.snapshot(), model,
            timeout_gate, ("single",))
        outcome = report["strategies"]["single"]["failure_outcomes"]
        self.assertEqual({"timeouts": 1, "cancellations": 0}, outcome)
        self.assertEqual(0, len(model.calls))

    def test_fake_cancellation_is_counted_without_provider_call(self) -> None:
        model = FakeChatModel()

        def cancel_gate(_operation, _instance, _system, _user, _budget):
            raise ModelError("injected offline cancellation", category="client_cancelled")

        report = evaluate_snapshot("offline-cancel", START, END, self.snapshot(), model,
            cancel_gate, ("single",))
        outcome = report["strategies"]["single"]["failure_outcomes"]
        self.assertEqual({"timeouts": 0, "cancellations": 1}, outcome)
        self.assertEqual(0, len(model.calls))


if __name__ == "__main__":
    unittest.main()

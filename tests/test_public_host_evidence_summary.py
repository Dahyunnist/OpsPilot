import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class PublicHostEvidenceSummaryTests(unittest.TestCase):
    def test_summary_has_only_minimal_synthetic_evidence(self):
        report = json.loads((ROOT / "reports/op1-op2-synthetic-host-evidence-summary.json").read_text(encoding="utf-8"))
        self.assertEqual(report["artifact_type"], "op1_op2_synthetic_host_evidence_summary")
        self.assertIs(report["synthetic_only"], True)
        self.assertEqual(report["op1_slow_sql"]["fault_duration_ms"], 1586.8)
        self.assertEqual(report["op1_slow_sql"]["recovery_duration_ms"], 43.7)
        self.assertIs(report["op1_slow_sql"]["telemetry_correlated"], True)
        self.assertIs(report["op1_slow_sql"]["earlier_trace_correlation_failures_preserved"], True)
        self.assertEqual(report["op2_bad_release_mcp"]["http_status"], 502)
        self.assertEqual(report["op2_bad_release_mcp"]["mcp_verification_status"], "passed")
        self.assertIs(report["op2_bad_release_mcp"]["containers_empty_after_cleanup"], True)
        self.assertIs(report["op2_bad_release_mcp"]["volumes_deleted"], False)
        forbidden = {"run_id", "order_id", "compose_project", "ledger", "csv", "account", "balance", "amount", "trace_id", "absolute_path"}
        self.assertTrue(forbidden.isdisjoint(report))
        self.assertEqual(set(report), {"schema_version", "artifact_type", "synthetic_only", "op1_slow_sql", "op2_bad_release_mcp", "scope"})


if __name__ == "__main__":
    unittest.main()

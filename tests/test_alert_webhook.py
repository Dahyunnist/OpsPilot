import json
import io
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from concurrent.futures import ThreadPoolExecutor

import pytest
from unittest.mock import patch

from opspilot.alert_webhook import AlertConverger, consume_jsonl, make_handler, resolve_live_envelope
from unittest.mock import patch


def alert(service, *, status="firing"):
    return {"status": status, "labels": {"alertname": f"{service}HighErrorRate",
            "service": service, "root_cause_key": "checkout-db-pool"},
            "annotations": {"summary": f"Synthetic alert for {service}",
                            "description": "synthetic fixture"},
            "startsAt": "2026-12-06T00:00:00Z"}


def _expired_quiet_clock(envelope):
    last_seen = datetime.fromisoformat(envelope["last_seen_at"].replace("Z", "+00:00"))
    return last_seen + timedelta(seconds=envelope["window_seconds"])


def test_six_related_alerts_schedule_one_pipeline_within_window():
    triggered = []
    clock_value = [100.0]
    converger = AlertConverger(triggered.append, clock=lambda: clock_value[0])
    result = converger.submit({"alerts": [alert(name) for name in
        ("gateway", "orders", "inventory", "payment", "redis", "postgres")]})
    assert result == {"status": "accepted", "accepted_alerts": 6,
                      "coalesced_alerts": 5, "pipeline_triggers": 1,
                      "pipeline_trigger_failures": 0, "rejected_alerts": 0}
    assert len(triggered) == 1
    assert triggered[0]["alert_count"] == 6
    assert triggered[0]["incident_key"] == "topology:gateway:checkout-db-pool"
    assert triggered[0]["incident_id"]
    assert converger._active["topology:gateway:checkout-db-pool"].repeat_count == 5

    clock_value[0] += 60
    next_result = converger.submit({"alerts": [alert("gateway")]})
    assert next_result["pipeline_triggers"] == 1
    assert len(triggered) == 2

    clock_value[0] += 50
    assert converger.submit({"alerts": [alert("orders")]})["pipeline_triggers"] == 0
    clock_value[0] += 59
    assert converger.submit({"alerts": [alert("payment")]})["pipeline_triggers"] == 0
    clock_value[0] += 60
    assert converger.submit({"alerts": [alert("gateway")]})["pipeline_triggers"] == 1
    assert len(triggered) == 3


def test_resolved_alerts_do_not_start_pipeline_and_bad_key_fails_closed():
    triggered = []
    converger = AlertConverger(triggered.append)
    assert converger.submit({"alerts": [alert("gateway", status="resolved")]})["pipeline_triggers"] == 0
    with __import__("pytest").raises(ValueError, match="stable groupKey"):
        converger.submit({"alerts": [{"labels": {"service": "gateway"}}]})
    assert not triggered


def test_concurrent_alert_burst_triggers_once():
    triggered = []
    converger = AlertConverger(triggered.append)
    payload = {"groupKey": "burst-group", "alerts": [alert("gateway")]}
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _index: converger.submit(payload), range(32)))
    assert sum(result["pipeline_triggers"] for result in results) == 1
    assert len(triggered) == 1


def test_capacity_rejects_new_incident_without_evicting_live_dedupe_key():
    triggered = []
    clock_value = [100.0]
    converger = AlertConverger(triggered.append, max_incidents=1,
                               clock=lambda: clock_value[0])
    first = {"alerts": [{**alert("gateway"), "labels": {
        **alert("gateway")["labels"], "root_cause_key": "root-a"}}]}
    second = {"alerts": [{**alert("payment"), "labels": {
        **alert("payment")["labels"], "root_cause_key": "root-b"}}]}

    assert converger.submit(first)["pipeline_triggers"] == 1
    rejected = converger.submit(second)
    assert rejected["status"] == "overloaded"
    assert rejected["rejected_alerts"] == 1
    assert rejected["pipeline_triggers"] == 0
    repeated = converger.submit(first)
    assert repeated["pipeline_triggers"] == 0
    assert repeated["coalesced_alerts"] == 1
    assert len(triggered) == 1


def test_webhook_returns_503_when_incident_capacity_is_full():
    converger = AlertConverger(lambda _envelope: None, max_incidents=1)
    handler_class = make_handler(converger)

    def post(root, service):
        item = alert(service)
        item["labels"]["root_cause_key"] = root
        payload = json.dumps({"alerts": [item]}).encode("utf-8")
        handler = handler_class.__new__(handler_class)
        handler.path = "/alerts/webhook"
        handler.headers = {"Content-Length": str(len(payload))}
        handler.rfile = io.BytesIO(payload)
        handler.wfile = io.BytesIO()
        status = []
        handler.send_response = status.append
        handler.send_header = lambda *_args: None
        handler.end_headers = lambda: None
        handler.do_POST()
        return status[0], json.loads(handler.wfile.getvalue())

    assert post("root-a", "gateway")[0] == 202
    overloaded_status, overloaded_body = post("root-b", "payment")
    assert overloaded_status == 503
    assert overloaded_body["status"] == "overloaded"
    assert overloaded_body["rejected_alerts"] == 1
    assert post("root-a", "gateway")[1]["pipeline_triggers"] == 0


def test_webhook_cli_configures_active_incident_capacity(tmp_path):
    from opspilot import alert_webhook

    captured = {}
    def fake_serve(converger, host, port, **kwargs):
        captured.update(converger=converger, host=host, port=port, **kwargs)

    with patch("opspilot.alert_webhook.serve", side_effect=fake_serve):
        assert alert_webhook.main(["--host", "127.0.0.1", "--port", "0",
            "--queue", str(tmp_path / "queue.jsonl"), "--max-active-incidents", "3"]) == 0

    assert captured["converger"].max_incidents == 3
    assert captured["host"] == "127.0.0.1"
    assert captured["port"] == 0


def test_webhook_returns_503_when_new_incident_cannot_be_spooled():
    attempts = []
    persisted = []

    def enqueue(envelope):
        attempts.append(envelope)
        if len(attempts) == 1:
            raise OSError("synthetic spool full")
        persisted.append(envelope)

    handler_class = make_handler(AlertConverger(enqueue))

    def post():
        payload = json.dumps({"alerts": [alert("gateway")]}).encode("utf-8")
        handler = handler_class.__new__(handler_class)
        handler.path = "/alerts/webhook"
        handler.headers = {"Content-Length": str(len(payload))}
        handler.rfile = io.BytesIO(payload)
        handler.wfile = io.BytesIO()
        status = []
        handler.send_response = status.append
        handler.send_header = lambda *_args: None
        handler.end_headers = lambda: None
        handler.do_POST()
        return status[0], json.loads(handler.wfile.getvalue())

    first_status, first_body = post()
    retry_status, retry_body = post()
    assert first_status == 503
    assert first_body["status"] == "retry"
    assert first_body["pipeline_trigger_failures"] == 1
    assert retry_status == 202
    assert retry_body["pipeline_triggers"] == 1
    assert len(persisted) == 1


def test_webhook_returns_503_when_incident_update_cannot_be_spooled():
    update_attempts = []
    updates = []

    def update(envelope):
        update_attempts.append(envelope)
        if len(update_attempts) == 1:
            raise OSError("synthetic spool full")
        updates.append(envelope)

    handler_class = make_handler(AlertConverger(lambda _envelope: None, update=update))

    def post():
        payload = json.dumps({"alerts": [alert("gateway")]}).encode("utf-8")
        handler = handler_class.__new__(handler_class)
        handler.path = "/alerts/webhook"
        handler.headers = {"Content-Length": str(len(payload))}
        handler.rfile = io.BytesIO(payload)
        handler.wfile = io.BytesIO()
        status = []
        handler.send_response = status.append
        handler.send_header = lambda *_args: None
        handler.end_headers = lambda: None
        handler.do_POST()
        return status[0], json.loads(handler.wfile.getvalue())

    assert post()[0] == 202
    first_retry_status, first_retry_body = post()
    assert first_retry_status == 503
    assert first_retry_body["status"] == "retry"
    retry_status, retry_body = post()
    assert retry_status == 202
    assert retry_body["coalesced_alerts"] == 1
    assert len(updates) == 1
    assert updates[0]["repeat_count"] == 2


def test_unknown_services_do_not_coalesce_by_shared_root_label():
    triggered = []
    converger = AlertConverger(triggered.append)
    payload = {"alerts": [alert("unknown-a"), alert("unknown-b")]}
    result = converger.submit(payload)
    assert result["pipeline_triggers"] == 2
    assert len(triggered) == 2
    assert triggered[0]["incident_key"] != triggered[1]["incident_key"]


def test_failed_trigger_releases_incident_for_retry():
    attempts = []
    def trigger(_envelope):
        attempts.append(True)
        if len(attempts) == 1:
            raise OSError("synthetic spool failure")
    converger = AlertConverger(trigger)
    payload = {"groupKey": "retry-group", "alerts": [alert("gateway")]}
    assert converger.submit(payload)["pipeline_trigger_failures"] == 1
    assert converger.submit(payload)["pipeline_triggers"] == 1
    assert len(attempts) == 2


def test_envelope_reports_configured_convergence_window():
    triggered = []
    converger = AlertConverger(triggered.append, window_seconds=30)
    converger.submit({"groupKey": "window-group", "alerts": [alert("gateway")]})
    assert triggered[0]["window_seconds"] == 30


def test_http_webhook_accepts_alertmanager_payload():
    triggered = []
    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(AlertConverger(triggered.append)))
    except OSError as exc:
        pytest.skip(f"local socket unavailable in this execution environment: {type(exc).__name__}")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        body = json.dumps({"version": "4", "groupKey": "checkout-db-pool",
                           "alerts": [alert("gateway")] }).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/alerts/webhook",
                                         data=body, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=2) as response:
                result = json.loads(response.read())
        except OSError as exc:
            pytest.skip(f"loopback HTTP blocked in this execution environment: {type(exc).__name__}")
        assert result["pipeline_triggers"] == 1
        assert len(triggered) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_webhook_handler_rejects_bad_path_auth_and_payload_in_process():
    triggered = []
    handler_class = make_handler(AlertConverger(triggered.append), token="synthetic-token")

    def invoke(path, body=b"{}", authorization="Bearer synthetic-token"):
        handler = handler_class.__new__(handler_class)
        handler.path = path
        handler.headers = {"Content-Length": str(len(body)), "Authorization": authorization}
        handler.rfile = io.BytesIO(body)
        handler.wfile = io.BytesIO()
        status = []
        handler.send_response = status.append
        handler.send_header = lambda *_args: None
        handler.end_headers = lambda: None
        errors = []
        handler.send_error = lambda code, *_args: errors.append(code)
        handler.do_POST()
        if errors:
            return errors[0], None
        return status[0], json.loads(handler.wfile.getvalue())

    assert invoke("/wrong-path", json.dumps({"alerts": [alert("gateway")]}).encode())[0] == 404
    assert invoke("/alerts/webhook", json.dumps({"alerts": [alert("gateway")]}).encode(),
                  authorization="Bearer wrong-token")[0] == 401
    status, response = invoke("/alerts/webhook", b"not-json")
    assert status == 400
    assert "error" in response
    status, response = invoke("/alerts/webhook", b"{}")
    assert status == 400
    assert "error" in response
    assert triggered == []


def test_spool_consumer_live_rules_success_and_idempotent_retry(tmp_path):
    spool, results = tmp_path / "queue.jsonl", tmp_path / "results.jsonl"
    trigger = []
    converger = AlertConverger(trigger.append)
    converger.submit({"groupKey": "synthetic-root", "alerts": [alert(service) for service in
        ("gateway", "orders", "inventory", "payment", "redis", "postgres")]})
    spool.write_text(json.dumps(trigger[0]) + "\n", encoding="utf-8")
    report = {"status": "concluded", "root_causes": ["pool_exhaustion"],
              "source_status": {source: "ok" for source in ("metrics", "logs", "traces", "deployments")}}
    with patch("opspilot.alert_webhook.investigate_live", return_value=report) as live:
        first = consume_jsonl(spool, results, resolver=lambda env: resolve_live_envelope(env,
            telemetry=object()), wall_clock=lambda: _expired_quiet_clock(trigger[0]))
        second = consume_jsonl(spool, results, resolver=lambda _env: report)
    row = json.loads(results.read_text(encoding="utf-8").splitlines()[0])
    assert first["investigated"] == 1
    assert second["duplicates"] == 1
    assert row["status"] == "concluded"
    assert row["conclusion"] == "pool_exhaustion"
    assert row["model_calls"] == 0
    assert len(results.read_text(encoding="utf-8").splitlines()) == 1
    live.assert_called_once()


def test_spool_consumer_retries_bad_window_or_source_error_without_ack(tmp_path):
    spool, results = tmp_path / "queue.jsonl", tmp_path / "results.jsonl"
    envelope = {"incident_id": "synthetic-incident", "incident_key": "synthetic-root",
                "last_seen_at": "2026-12-06T00:00:00Z", "window_seconds": 60,
                "alerts": [{"startsAt": "2026-12-06T00:00:00Z"}]}
    spool.write_text(json.dumps(envelope) + "\n", encoding="utf-8")
    attempts = []
    def resolver(_envelope):
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("synthetic resolver failure")
        return {"status": "insufficient_evidence", "root_causes": [],
                "source_status": {"metrics": "ok", "logs": "partial", "traces": "ok", "deployments": "ok"}}
    ready_clock = lambda: datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc)
    assert consume_jsonl(spool, results, resolver=resolver, wall_clock=ready_clock)["failed"] == 1
    assert spool.exists()
    assert consume_jsonl(spool, results, resolver=resolver, wall_clock=ready_clock)["failed"] == 1
    assert spool.exists()
    assert not results.exists() or not results.read_text(encoding="utf-8").strip()


def test_default_resolver_rejects_missing_or_unbounded_timestamp_without_network():
    with pytest.raises(ValueError, match="timestamp missing"):
        resolve_live_envelope({"incident_id": "i", "alerts": [{"startsAt": ""}]}, telemetry=object())
    with pytest.raises(ValueError, match="time window"):
        resolve_live_envelope({"incident_id": "i", "alerts": [
            {"startsAt": "2026-12-01T00:00:00Z", "endsAt": "2026-12-03T00:00:00Z"}]}, telemetry=object())


def test_alertmanager_unset_ends_at_uses_bounded_active_window():
    envelope = {"incident_id": "synthetic-active", "alerts": [{
        "startsAt": "2026-12-06T00:00:00Z", "endsAt": "0001-01-01T00:00:00Z"}]}
    with patch("opspilot.alert_webhook.investigate_live", return_value={"root_causes": []}) as live:
        resolve_live_envelope(envelope, telemetry=object())
    assert live.call_args.args[:2] == ("2026-12-06T00:00:00Z", "2026-12-06T00:01:00Z")


def test_alertmanager_malformed_end_timestamp_fails_closed():
    envelope = {"incident_id": "synthetic-active", "alerts": [{
        "startsAt": "2026-12-06T00:00:00Z", "endsAt": "not-a-time"}]}
    with pytest.raises(ValueError):
        resolve_live_envelope(envelope, telemetry=object())


def test_consume_once_cli_uses_explicit_spool_and_result_paths(tmp_path, capsys):
    from opspilot.alert_webhook import main
    spool, results = tmp_path / "in.jsonl", tmp_path / "out.jsonl"
    expected = {"consumed": 0, "investigated": 0, "abstained": 0, "failed": 0,
                "duplicates": 0, "deferred": 0}
    with patch("opspilot.alert_webhook.consume_jsonl", return_value=expected) as consume:
        assert main(["--consume-once", "--queue", str(spool), "--results", str(results)]) == 0
    consume.assert_called_once_with(spool.resolve(), results.resolve(), strategy="rules",
                                    allow_model_egress=False, cost_cap_usd=None)
    assert json.loads(capsys.readouterr().out) == expected


def test_serve_consumer_retries_deferred_incident_after_quiet_window(tmp_path):
    from opspilot.alert_webhook import serve_consumer

    spool, results = tmp_path / "serve-queue.jsonl", tmp_path / "serve-results.jsonl"
    now = [datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)]
    envelope = {"incident_id": "serve-incident", "last_seen_at": now[0].isoformat(),
                "window_seconds": 60, "alert_count": 1,
                "alerts": [alert("gateway")]}
    spool.write_text(json.dumps(envelope) + "\n", encoding="utf-8")
    results_seen = []
    resolver_calls = []

    def consume(queue_path, result_path):
        result = consume_jsonl(queue_path, result_path,
            resolver=lambda item: (resolver_calls.append(item) or _two_source_live_report()),
            wall_clock=lambda: now[0])
        results_seen.append(result)
        return result

    stop_event = threading.Event()
    delays = []
    def wait(delay):
        delays.append(delay)
        if len(delays) == 1:
            now[0] += timedelta(seconds=60)
            return False
        stop_event.set()
        return True

    polls = serve_consumer(spool, results, poll_interval_seconds=1,
        max_error_backoff_seconds=4, stop_event=stop_event, wait=wait, consume=consume)

    assert polls == 2
    assert delays == [1, 1]
    assert results_seen[0]["deferred"] == 1
    assert results_seen[1]["investigated"] == 1
    assert len(resolver_calls) == 1
    assert len(results.read_text(encoding="utf-8").splitlines()) == 1
    assert spool.read_text(encoding="utf-8") == json.dumps(envelope) + "\n"


def test_serve_consumer_backs_off_and_stop_keeps_spooled_incident(tmp_path):
    from opspilot.alert_webhook import serve_consumer

    spool, results = tmp_path / "retry-queue.jsonl", tmp_path / "retry-results.jsonl"
    source = '{"incident_id":"retry-incident"}\n'
    spool.write_text(source, encoding="utf-8")
    stop_event = threading.Event()
    delays, attempts = [], []

    def consume(queue_path, _result_path):
        assert queue_path.read_text(encoding="utf-8") == source
        attempts.append(len(attempts) + 1)
        if len(attempts) < 3:
            raise OSError("synthetic transient consume failure")
        return {"failed": 0}

    def wait(delay):
        delays.append(delay)
        if len(attempts) == 3:
            stop_event.set()
            return True
        return False

    polls = serve_consumer(spool, results, poll_interval_seconds=1,
        max_error_backoff_seconds=4, stop_event=stop_event, wait=wait, consume=consume)

    assert polls == 3
    assert delays == [1, 2, 1]
    assert attempts == [1, 2, 3]
    assert spool.read_text(encoding="utf-8") == source


def test_serve_consumer_keyboard_interrupt_stops_after_current_poll(tmp_path):
    from opspilot.alert_webhook import serve_consumer

    spool, results = tmp_path / "interrupt-queue.jsonl", tmp_path / "interrupt-results.jsonl"
    source = '{"incident_id":"pending-at-stop"}\n'
    spool.write_text(source, encoding="utf-8")

    def interrupt(_delay):
        raise KeyboardInterrupt

    polls = serve_consumer(spool, results, poll_interval_seconds=1,
        max_error_backoff_seconds=2, stop_event=threading.Event(), wait=interrupt,
        consume=lambda *_paths: {"failed": 0})

    assert polls == 1
    assert spool.read_text(encoding="utf-8") == source
    assert not results.exists()


def test_serve_cli_installs_sigterm_stop_and_keeps_rules_default(tmp_path, capsys):
    from opspilot import alert_webhook

    signals = []
    captured = {}
    def fake_serve(queue_path, result_path, **kwargs):
        captured.update(queue=queue_path, results=result_path, **kwargs)
        signals[0][1](signal.SIGTERM, None)
        assert kwargs["stop_event"].is_set()
        return 3

    import signal
    with patch("opspilot.alert_webhook.signal.signal",
               side_effect=lambda signum, handler: signals.append((signum, handler)) or
                   (lambda *_args: None)), \
         patch("opspilot.alert_webhook.serve_consumer", side_effect=fake_serve):
        assert alert_webhook.main(["--serve", "--queue", str(tmp_path / "q"),
            "--results", str(tmp_path / "r"), "--poll-interval-seconds", "0.5",
            "--error-backoff-max-seconds", "4"]) == 0

    assert len(signals) == 2
    assert captured["poll_interval_seconds"] == 0.5
    assert captured["max_error_backoff_seconds"] == 4
    assert json.loads(capsys.readouterr().out) == {
        "status": "stopped", "polls": 3, "strategy": "rules"}


def test_serve_cli_stops_cleanly_on_keyboard_interrupt(tmp_path, capsys):
    from opspilot import alert_webhook

    signal_calls = []
    with patch("opspilot.alert_webhook.signal.signal",
               side_effect=lambda *args: signal_calls.append(args) or
                   (lambda *_signal_args: None)), \
         patch("opspilot.alert_webhook.serve_consumer", side_effect=KeyboardInterrupt):
        assert alert_webhook.main(["--serve", "--queue", str(tmp_path / "q"),
                                   "--results", str(tmp_path / "r")]) == 0

    assert len(signal_calls) == 2
    assert json.loads(capsys.readouterr().out) == {
        "status": "stopped", "polls": 0, "strategy": "rules"}


def test_alert_storm_dispatches_one_budget_degraded_investigation_with_citations():
    from pathlib import Path
    from opspilot.agents import investigate_multi_agent
    from opspilot.cli import load_incidents
    from opspilot.investigator import investigate

    incident = load_incidents(Path("data/incidents.jsonl"))["pool-01"]
    baseline = investigate(incident)
    dispatched = []

    class FakeProvider:
        model = "synthetic"
        timeout = 1
        calls = 0

        def complete(self, *_args, **_kwargs):
            self.calls += 1
            raise AssertionError("cost gate must stop before provider call")

    provider = FakeProvider()

    def dispatch(_envelope):
        dispatched.append(investigate_multi_agent(incident, baseline, token_budget=1200,
            cost_cap_usd=0.001))

    payload = {"groupKey": "storm-root", "alerts": [alert(service) for service in
        ("gateway", "orders", "inventory", "payment", "redis")]}
    converger = AlertConverger(dispatch)
    with patch("opspilot.agents.ChatModel", return_value=provider):
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda _i: converger.submit(payload), range(5)))

    assert len(dispatched) == 1
    degraded = dispatched[0]
    assert degraded["mode"] == "multi_agent_degraded"
    assert degraded["trace"]["events"][0]["reason"] == "cost_reservation"
    assert degraded["adjudication"]["confidence"] is None
    assert degraded["adjudication"]["confidence_label"] == "unscored"
    assert degraded["adjudication"]["evidence_ids"]
    assert degraded["adjudication"]["citation_validation"]["all_references_support_hypothesis"]
    assert provider.calls == 0
    assert degraded["model"]["calls"] == 0


def _two_source_live_report():
    return {"incident_id": "synthetic-two-source", "status": "concluded",
        "window": {"start": "2026-12-06T00:00:00Z", "end": "2026-12-06T00:01:00Z"},
        "root_causes": ["database_pool_exhaustion"],
        "debug_body": "private synthetic body must never persist",
        "source_status": {source: "ok" for source in ("metrics", "logs", "traces", "deployments")},
        "hypotheses": [{"id": "database_pool_exhaustion", "title": "pool pressure",
            "support": [{"source": "logs", "record_id": "l-1", "reason": "signal"},
                        {"source": "traces", "record_id": "t-1", "reason": "signal"}]}],
        "_internal_agent_evidence": [
            {"record_id": "l-1", "source": "logs", "timestamp": "2026-12-06T00:00:02Z",
             "service": "orders", "trace_id": "trace-a", "attributes": {"error_type": "OperationalError"}},
            {"record_id": "t-1", "source": "traces", "timestamp": "2026-12-06T00:00:03Z",
             "service": "orders", "trace_id": "trace-a", "attributes": {"operation": "postgres.query"}},
        ]}


def test_live_agent_adapter_accepts_only_existing_two_source_support_refs():
    from opspilot.alert_webhook import _live_agent_adapter
    report = _two_source_live_report()
    adapted = _live_agent_adapter(report)
    assert adapted is not None
    incident, baseline = adapted
    assert incident["incident_id"] == report["incident_id"]
    assert baseline["hypotheses"][0]["strong_support"] == ["l-1", "t-1"]
    assert {row["source"] for row in baseline["query_trace"]} == {"logs", "traces"}
    assert "private synthetic body" not in json.dumps(baseline)

    single_source = _two_source_live_report()
    single_source["hypotheses"][0]["support"].pop()
    assert _live_agent_adapter(single_source) is None

    bad_reference = _two_source_live_report()
    bad_reference["hypotheses"][0]["support"][1]["record_id"] = "missing"
    assert _live_agent_adapter(bad_reference) is None

    wrong_source = _two_source_live_report()
    wrong_source["hypotheses"][0]["support"][1]["source"] = "logs"
    assert _live_agent_adapter(wrong_source) is None

    untrusted_record = _two_source_live_report()
    untrusted_record["_internal_agent_evidence"][0]["raw"] = {"message": "must reject"}
    assert _live_agent_adapter(untrusted_record) is None


def test_public_degradation_summary_keeps_only_bounded_phase_and_reason_codes():
    from opspilot.alert_webhook import _public_multi_result
    private_detail = "synthetic provider exception detail must not persist"
    report = _public_multi_result({
        "mode": "multi_agent_degraded",
        "adjudication": {"status": "degraded", "confidence": None,
            "confidence_label": "unscored", "evidence_ids": []},
        "trace": {"events": [{"event": "graceful_degradation",
            "phase": "unexpected-phase", "reason": private_detail}]},
        "model": {"calls": 1},
    }, "synthetic-incident")
    assert report["degradation"] == {"phase": "unknown", "reason": "other"}
    assert private_detail not in json.dumps(report)


def test_internal_agent_evidence_export_is_bounded_and_body_free():
    from opspilot.live_investigation import _agent_evidence_export
    exported = _agent_evidence_export({"logs": {"records": [{
        "record_id": "logs:synthetic-1", "source": "logs", "timestamp": "2026-12-06T00:00:00Z",
        "service": "orders", "trace_id": "trace-synthetic", "attributes": {
            "error_type": "OperationalError", "message": "private body must not pass"},
        "raw": {"message": "private body must not pass"}}]}})
    assert len(exported) == 1
    encoded = json.dumps(exported)
    assert "private body" not in encoded
    assert "raw" not in encoded
    assert exported[0]["attributes"] == {"error_type": "OperationalError"}


def test_multi_consumer_budget_gate_precedes_provider_and_persists_no_raw_body(tmp_path):
    from opspilot.alert_webhook import consume_jsonl
    spool, results = tmp_path / "multi.jsonl", tmp_path / "multi-results.jsonl"
    spool.write_text(json.dumps({"incident_id": "synthetic-two-source", "alerts": [],
        "last_seen_at": "2026-12-06T00:00:00Z", "window_seconds": 60}) + "\n",
                     encoding="utf-8")
    constructions = []

    class FakeProvider:
        def __init__(self):
            constructions.append(True)
            raise AssertionError("reservation must reject before provider construction")

    with patch("opspilot.alert_webhook.resolve_live_envelope", return_value=_two_source_live_report()), \
         patch("opspilot.agents.ChatModel", FakeProvider):
        counts = consume_jsonl(spool, results, strategy="multi", allow_model_egress=True,
                               cost_cap_usd=0.000000001,
                               wall_clock=lambda: datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc))
    row = json.loads(results.read_text(encoding="utf-8").splitlines()[0])
    assert counts["investigated"] == 1
    assert row["mode"] == "multi_agent_degraded"
    assert row["model_calls"] == 0
    assert row["adjudication"]["evidence_ids"] == ["l-1", "t-1"]
    assert row["adjudication"]["confidence"] is None
    assert row["adjudication"]["confidence_label"] == "unscored"
    assert row["usage"]["estimated_cost_usd"] == 0.0
    assert row["usage"]["reserved_cost_usd"] > 0.000000001
    assert constructions == []
    assert "private synthetic body" not in results.read_text(encoding="utf-8")


def test_multi_consumer_dispatches_valid_two_source_adapter_and_sanitizes_result(tmp_path):
    from opspilot.alert_webhook import consume_jsonl
    spool, results = tmp_path / "valid-multi.jsonl", tmp_path / "valid-results.jsonl"
    spool.write_text(json.dumps({"incident_id": "synthetic-two-source", "alerts": [],
        "last_seen_at": "2026-12-06T00:00:00Z", "window_seconds": 60}) + "\n",
                     encoding="utf-8")
    fake_multi_result = {"mode": "multi_agent", "model": {"calls": 1},
        "adjudication": {"status": "probable", "root_cause": "database connection pool exhausted",
            "confidence": 0.8, "evidence_ids": ["l-1", "t-1"],
            "ranked_causes": [{"id": "pool_exhaustion", "cause": "database connection pool exhausted",
                               "evidence_ids": ["l-1", "t-1"]}],
            "uncertainty": "private synthetic body must never persist",
            "citation_validation": {"all_references_exist": True, "all_references_support_hypothesis": True,
                                    "valid_count": 2, "independent_sources": 2}},
        "trace": {"spent_tokens": 10, "estimated_cost_usd": 0.001,
                  "cost_estimate_basis": "provider_usage"},
        "baseline": {"query_trace": [{"records": [{"message": "private synthetic body must never persist"}]}]}}
    with patch("opspilot.alert_webhook.resolve_live_envelope", return_value=_two_source_live_report()), \
         patch("opspilot.agents.investigate_multi_agent", return_value=fake_multi_result) as dispatch:
        counts = consume_jsonl(spool, results, strategy="multi", allow_model_egress=True,
                               cost_cap_usd=0.50,
                               wall_clock=lambda: datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc))
    row = json.loads(results.read_text(encoding="utf-8").splitlines()[0])
    dispatch.assert_called_once()
    baseline = dispatch.call_args.args[1]
    assert baseline["hypotheses"][0]["strong_support"] == ["l-1", "t-1"]
    assert counts["investigated"] == 1
    assert row["mode"] == "multi_agent"
    assert row["adjudication"]["evidence_ids"] == ["l-1", "t-1"]
    assert "private synthetic body" not in results.read_text(encoding="utf-8")


def test_multi_cli_requires_explicit_egress_and_bounded_cap(tmp_path):
    from opspilot.alert_webhook import main
    expected = {"consumed": 0, "investigated": 0, "abstained": 0, "failed": 0,
                "duplicates": 0, "deferred": 0}
    queue, results = tmp_path / "cli-queue.jsonl", tmp_path / "cli-results.jsonl"
    with patch("opspilot.alert_webhook.consume_jsonl", return_value=expected) as consume:
        assert main(["--consume-once", "--strategy", "multi", "--allow-model-egress",
                     "--cost-cap-usd", "0.50", "--queue", str(queue),
                     "--results", str(results)]) == 0
    consume.assert_called_once_with(queue.resolve(), results.resolve(), strategy="multi",
                                    allow_model_egress=True, cost_cap_usd=0.50)

    with pytest.raises(SystemExit):
        main(["--consume-once", "--strategy", "multi", "--queue", str(tmp_path / "q"),
              "--results", str(tmp_path / "r")])
    with pytest.raises(SystemExit):
        main(["--consume-once", "--strategy", "multi", "--allow-model-egress",
              "--cost-cap-usd", "0.51", "--queue", str(tmp_path / "q"),
              "--results", str(tmp_path / "r")])


def test_multi_cli_rejections_construct_no_provider(tmp_path):
    from opspilot.alert_webhook import main
    constructed = []

    class FakeProvider:
        def __init__(self):
            constructed.append(True)

    with patch("opspilot.agents.ChatModel", FakeProvider):
        for extra in ([], ["--allow-model-egress", "--cost-cap-usd", "0.5001"]):
            with pytest.raises(SystemExit):
                main(["--consume-once", "--strategy", "multi", "--queue", str(tmp_path / "q"),
                      "--results", str(tmp_path / "r"), *extra])
    assert constructed == []


def test_multi_single_source_falls_back_to_rules_without_provider_or_raw_persistence(tmp_path):
    from opspilot.alert_webhook import consume_jsonl
    spool, results = tmp_path / "single-source.jsonl", tmp_path / "single-results.jsonl"
    spool.write_text(json.dumps({"incident_id": "synthetic-one-source", "alerts": [],
        "last_seen_at": "2026-12-06T00:00:00Z", "window_seconds": 60}) + "\n",
                     encoding="utf-8")
    report = _two_source_live_report()
    report["debug_body"] = "private synthetic raw body"
    report["hypotheses"][0]["support"] = report["hypotheses"][0]["support"][:1]
    report["_internal_agent_evidence"] = report["_internal_agent_evidence"][:1]
    constructed = []

    class FakeProvider:
        def __init__(self):
            constructed.append(True)

    with patch("opspilot.alert_webhook.resolve_live_envelope", return_value=report), \
         patch("opspilot.agents.ChatModel", FakeProvider):
        consume_jsonl(spool, results, strategy="multi", allow_model_egress=True, cost_cap_usd=0.50,
                      wall_clock=lambda: datetime(2026, 12, 6, 0, 1, tzinfo=timezone.utc))
    row = json.loads(results.read_text(encoding="utf-8").splitlines()[0])
    assert row["mode"] == "rules"
    assert row["multi_fallback"] == "insufficient_or_invalid_live_evidence"
    assert row["model_calls"] == 0
    assert constructed == []
    assert "private synthetic raw body" not in results.read_text(encoding="utf-8")


def test_default_alert_storm_runs_one_rules_investigation(tmp_path):
    from opspilot.alert_webhook import consume_jsonl
    triggered = []
    queue, results = tmp_path / "storm-queue.jsonl", tmp_path / "storm-results.jsonl"
    payload = {"groupKey": "storm-root", "alerts": [alert(service) for service in
        ("gateway", "orders", "inventory", "payment", "redis")]}
    converger = AlertConverger(triggered.append)
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda _i: converger.submit(payload), range(5)))
    assert len(triggered) == 1
    queue.write_text(json.dumps(triggered[0]) + "\n", encoding="utf-8")
    resolver_calls = []

    def resolver(_envelope):
        resolver_calls.append(True)
        return _two_source_live_report()

    with patch("opspilot.agents.ChatModel") as provider:
        counts = consume_jsonl(queue, results, resolver=resolver,
                               wall_clock=lambda: datetime.now(timezone.utc) + timedelta(seconds=61))
    row = json.loads(results.read_text(encoding="utf-8").splitlines()[0])
    assert counts["investigated"] == 1
    assert resolver_calls == [True]
    assert row["mode"] == "rules"
    assert row["model_calls"] == 0
    provider.assert_not_called()


def test_separate_alert_storm_updates_spool_but_investigates_once(tmp_path):
    from opspilot.alert_webhook import consume_jsonl
    queued = []
    event_time = [datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)]
    converger = AlertConverger(queued.append, update=queued.append,
        clock=lambda: 100.0, wall_clock=lambda: event_time[0])
    services = ("gateway", "orders", "inventory", "payment", "redis")
    with ThreadPoolExecutor(max_workers=5) as pool:
        trigger_counts = list(pool.map(lambda service:
            converger.submit({"alerts": [alert(service)]})["pipeline_triggers"], services))
    assert sum(trigger_counts) == 1
    assert len(queued) == 5
    assert max(item["alert_count"] for item in queued) == 5

    spool, results = tmp_path / "separate-storm.jsonl", tmp_path / "separate-results.jsonl"
    spool.write_text("".join(json.dumps(item) + "\n" for item in queued), encoding="utf-8")
    resolved = []

    def resolver(envelope):
        resolved.append(envelope)
        return _two_source_live_report()

    with patch("opspilot.agents.ChatModel") as provider:
        event_time[0] += timedelta(seconds=59)
        early = consume_jsonl(spool, results, resolver=resolver,
                              wall_clock=lambda: event_time[0])
        assert early["deferred"] == 1
        assert not resolved
        event_time[0] += timedelta(seconds=1)
        counts = consume_jsonl(spool, results, resolver=resolver,
                               wall_clock=lambda: event_time[0])
    row = json.loads(results.read_text(encoding="utf-8").splitlines()[0])
    assert counts["investigated"] == 1
    assert counts["duplicates"] == 4
    assert len(resolved) == 1
    assert resolved[0]["alert_count"] == 5
    assert {item["labels"]["service"] for item in resolved[0]["alerts"]} == {
        "gateway", "orders", "inventory", "payment", "redis"}
    assert row["mode"] == "rules"
    assert row["model_calls"] == 0
    provider.assert_not_called()


def test_webhook_to_spool_to_rules_worker_end_to_end_synthetic(tmp_path):
    from opspilot.alert_webhook import make_handler, consume_jsonl
    queue, results = tmp_path / "http-queue.jsonl", tmp_path / "http-results.jsonl"
    event_time = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
    queue_lock = threading.Lock()

    def enqueue(envelope):
        with queue_lock, queue.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(envelope) + "\n")

    converger = AlertConverger(enqueue, update=enqueue, clock=lambda: 10,
                               wall_clock=lambda: event_time)
    handler_class = make_handler(converger)
    responses = []
    response_lock = threading.Lock()

    def post_synthetic(service):
        payload = json.dumps({"alerts": [alert(service)]}).encode("utf-8")
        handler = handler_class.__new__(handler_class)
        handler.path = "/alerts/webhook"
        handler.headers = {"Content-Length": str(len(payload))}
        handler.rfile = io.BytesIO(payload)
        handler.wfile = io.BytesIO()
        status = []
        handler.send_response = status.append
        handler.send_header = lambda *_args: None
        handler.end_headers = lambda: None
        handler.do_POST()
        body = json.loads(handler.wfile.getvalue())
        with response_lock:
            responses.append((status[0], body))

    services = ("gateway", "orders", "inventory", "payment", "redis")
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(post_synthetic, services))
    assert all(status == 202 for status, _body in responses)
    assert sum(body["pipeline_triggers"] for _status, body in responses) == 1

    resolved = []
    def resolver(envelope):
        resolved.append(envelope)
        return _two_source_live_report()

    with patch("opspilot.agents.ChatModel") as provider:
        counts = consume_jsonl(queue, results, resolver=resolver,
            wall_clock=lambda: event_time + timedelta(seconds=60))
    result = json.loads(results.read_text(encoding="utf-8").splitlines()[0])
    assert counts["investigated"] == 1
    assert counts["duplicates"] == 4
    assert len(resolved) == 1
    assert resolved[0]["alert_count"] == 5
    assert result["mode"] == "rules"
    assert result["model_calls"] == 0
    provider.assert_not_called()


@pytest.mark.parametrize("failure_mode", ["budget", "timeout"])
def test_webhook_storm_to_multi_degradation_end_to_end_synthetic(tmp_path, failure_mode):
    from opspilot.alert_webhook import make_handler, consume_jsonl

    queue, results = tmp_path / "multi-queue.jsonl", tmp_path / "multi-results.jsonl"
    event_time = datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc)
    queue_lock = threading.Lock()

    def enqueue(envelope):
        with queue_lock, queue.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(envelope) + "\n")

    converger = AlertConverger(enqueue, update=enqueue, clock=lambda: 10,
                               wall_clock=lambda: event_time)
    handler_class = make_handler(converger)
    responses = []
    response_lock = threading.Lock()

    def post_synthetic(service):
        payload = json.dumps({"alerts": [alert(service)]}).encode("utf-8")
        handler = handler_class.__new__(handler_class)
        handler.path = "/alerts/webhook"
        handler.headers = {"Content-Length": str(len(payload))}
        handler.rfile = io.BytesIO(payload)
        handler.wfile = io.BytesIO()
        status = []
        handler.send_response = status.append
        handler.send_header = lambda *_args: None
        handler.end_headers = lambda: None
        handler.do_POST()
        return status[0], json.loads(handler.wfile.getvalue())

    primary_status, primary_body = post_synthetic("gateway")
    assert primary_status == 202
    assert primary_body["pipeline_triggers"] == 1
    assert primary_body["coalesced_alerts"] == 0
    derivatives = ("orders", "inventory", "payment", "redis", "postgres")
    with ThreadPoolExecutor(max_workers=5) as pool:
        derivative_responses = list(pool.map(post_synthetic, derivatives))
    assert [status for status, _body in derivative_responses] == [202] * 5
    assert sum(body["pipeline_triggers"] for _status, body in derivative_responses) == 0
    assert sum(body["coalesced_alerts"] for _status, body in derivative_responses) == 5
    assert len(queue.read_text(encoding="utf-8").splitlines()) == 6

    resolved = []

    def resolver(envelope):
        resolved.append(envelope)
        return _two_source_live_report()

    provider_constructed = []
    provider_calls = []

    class FakeProvider:
        model = "synthetic"
        timeout = 1

        def __init__(self, *_args, **_kwargs):
            provider_constructed.append(True)

        def complete(self, *_args, **_kwargs):
            provider_calls.append(True)
            raise TimeoutError("synthetic provider timeout")

    cost_cap = 0.001 if failure_mode == "budget" else 0.50
    with patch("opspilot.agents.ChatModel", FakeProvider):
        counts = consume_jsonl(queue, results, resolver=resolver,
            strategy="multi", allow_model_egress=True,
            cost_cap_usd=cost_cap,
            wall_clock=lambda: event_time + timedelta(seconds=60))

    assert counts["failed"] == 0
    row = json.loads(results.read_text(encoding="utf-8").splitlines()[0])
    assert counts["investigated"] == 1
    assert counts["duplicates"] == 5
    assert len(resolved) == 1
    assert resolved[0]["alert_count"] == 6
    assert row["mode"] == "multi_agent_degraded"
    assert row["status"] == "degraded"
    assert row["adjudication"]["confidence"] is None
    assert row["adjudication"]["confidence_label"] == "unscored"
    assert row["adjudication"]["evidence_ids"]
    assert row["adjudication"]["citation_validation"]["all_references_support_hypothesis"]
    assert row["usage"]["cost_estimate_basis"] == "worst_case_reservation"
    if failure_mode == "budget":
        assert row["degradation"] == {"phase": "preflight", "reason": "cost_reservation"}
        assert row["model_calls"] == 0
        assert row["usage"]["estimated_cost_usd"] == 0.0
        assert row["usage"]["reserved_cost_usd"] > cost_cap
        assert provider_constructed == []
        assert provider_calls == []
    else:
        assert row["degradation"] == {"phase": "expert_collection", "reason": "expert_timeout"}
        assert len(provider_constructed) == 1
        assert len(provider_calls) == 2
        assert row["model_calls"] == 2
    assert "private synthetic body" not in results.read_text(encoding="utf-8")

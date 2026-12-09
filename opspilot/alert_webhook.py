"""Alertmanager webhook intake with a bounded 60-second incident coalescer."""

from __future__ import annotations

import json
import hmac
import logging
import os
import argparse
import signal
from datetime import datetime, timedelta, timezone
import math
import re
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from .live_investigation import investigate_live
from .telemetry import LabTelemetry

from .investigator import investigate

AGENT_CAUSE_TITLES = {
    "database_pool_exhaustion": "database connection pool exhausted",
    "payment_dependency_timeout": "downstream service exceeded request timeout",
    "invalid_release_configuration": "deployment introduced invalid order service configuration",
}
AGENT_CAUSE_IDS = {"database_pool_exhaustion": "pool_exhaustion",
                   "payment_dependency_timeout": "downstream_timeout",
                   "invalid_release_configuration": "config_error"}


def _live_agent_adapter(report: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Map actual live support refs to bounded in-memory agent records; reject gaps."""
    records = report.get("_internal_agent_evidence")
    if not isinstance(records, list) or len(records) > 80:
        return None
    by_id: dict[str, dict[str, Any]] = {}
    grouped: dict[str, list[dict[str, Any]]] = {}
    allowed_record_keys = {"record_id", "source", "timestamp", "service", "trace_id", "attributes"}
    allowed_attributes = {"name", "value", "version", "service.version", "error_type",
                          "status", "error", "operation", "duration_us", "span_id",
                          "parent_span_id", "peer.service", "peer_service", "http.status_code"}
    for row in records:
        if not isinstance(row, dict) or set(row) - allowed_record_keys:
            return None
        source, record_id = row.get("source"), row.get("record_id")
        if (source not in {"metrics", "logs", "traces", "deployments"} or
                not isinstance(record_id, str) or not record_id or len(record_id) > 160):
            return None
        if record_id in by_id:
            return None
        attrs = row.get("attributes", {})
        if not isinstance(attrs, dict) or set(attrs) - allowed_attributes:
            return None
        if any(not isinstance(value, (str, int, float, bool)) or len(str(value)) > 160
               for value in attrs.values()):
            return None
        if any(isinstance(value, float) and not math.isfinite(value) for value in attrs.values()):
            return None
        if (not isinstance(row.get("timestamp"), str) or len(row["timestamp"]) > 64 or
                not isinstance(row.get("service"), str) or len(row["service"]) > 80 or
                (row.get("trace_id") is not None and
                 (not isinstance(row.get("trace_id"), str) or len(row["trace_id"]) > 128))):
            return None
        safe = {key: row.get(key) for key in allowed_record_keys}
        by_id[record_id] = safe
        grouped.setdefault(source, []).append(safe)

    hypotheses = []
    for item in report.get("hypotheses", []):
        if not isinstance(item, dict):
            return None
        refs = item.get("support", [])
        if not isinstance(refs, list):
            return None
        supported: list[str] = []
        sources: set[str] = set()
        for ref in refs:
            if not isinstance(ref, dict):
                return None
            record_id, source = ref.get("record_id"), ref.get("source")
            record = by_id.get(record_id) if isinstance(record_id, str) else None
            if record is None or record.get("source") != source:
                return None
            if record_id not in supported:
                supported.append(record_id)
                sources.add(source)
        cause_id = item.get("id")
        if len(supported) >= 2 and len(sources) >= 2 and cause_id in AGENT_CAUSE_TITLES:
            hypotheses.append({"hypothesis_id": AGENT_CAUSE_IDS[cause_id], "title": AGENT_CAUSE_TITLES[cause_id],
                               "support": supported, "strong_support": supported,
                               "disposition": "leading" if item.get("id") in report.get("root_causes", []) else "candidate"})
    if not hypotheses:
        return None
    query_trace = [{"source": source, "records": rows} for source, rows in sorted(grouped.items()) if rows]
    incident_id = report.get("incident_id")
    incident = {"incident_id": incident_id if isinstance(incident_id, str) else "",
                "symptom": "Alertmanager incident; analyze validated live evidence only.",
                "window": report.get("window", {})}
    if (not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", incident["incident_id"]) or
            not isinstance(incident["window"], dict) or
            set(incident["window"]) != {"start", "end"}):
        return None
    try:
        start = datetime.fromisoformat(incident["window"]["start"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(incident["window"]["end"].replace("Z", "+00:00"))
        if (start.tzinfo is None or end.tzinfo is None or end <= start or
                (end - start).total_seconds() > 24 * 60 * 60):
            return None
    except (AttributeError, TypeError, ValueError):
        return None
    return incident, {"hypotheses": hypotheses, "query_trace": query_trace}


def _public_multi_result(result: dict[str, Any], incident_id: str) -> dict[str, Any]:
    adjudication = result.get("adjudication", {})
    trace = result.get("trace", {})
    model = result.get("model", {})
    if not isinstance(adjudication, dict):
        adjudication = {}
    if not isinstance(trace, dict):
        trace = {}
    if not isinstance(model, dict):
        model = {}
    allowed_titles = set(AGENT_CAUSE_TITLES.values())
    root_cause = adjudication.get("root_cause")
    if not isinstance(root_cause, str) or root_cause not in allowed_titles:
        root_cause = None
    status = adjudication.get("status")
    if not isinstance(status, str) or status not in {"probable", "insufficient_evidence", "degraded", "rejected"}:
        status = "insufficient_evidence"
    evidence_ids = adjudication.get("evidence_ids", [])
    if not isinstance(evidence_ids, list):
        evidence_ids = []
    evidence_ids = [value[:160] for value in evidence_ids if isinstance(value, str)][:8]
    ranked = adjudication.get("ranked_causes", [])
    if not isinstance(ranked, list):
        ranked = []
    ranked_causes = [{"id": row.get("id"), "cause": row.get("cause"),
                      "evidence_ids": [value[:160] for value in row.get("evidence_ids", [])
                          if isinstance(value, str)][:8]}
        for row in ranked[:3] if isinstance(row, dict) and isinstance(row.get("cause"), str)
        and row.get("cause") in allowed_titles
        and isinstance(row.get("evidence_ids", []), list)]
    confidence = adjudication.get("confidence")
    if (isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or
            not math.isfinite(confidence) or not 0 <= confidence <= 1):
        confidence = None
    confidence_label = adjudication.get("confidence_label")
    if not isinstance(confidence_label, str) or confidence_label not in {"unscored", "model_reported_unverified"}:
        confidence_label = "model_reported_unverified" if confidence is not None else "unscored"
    confidence_basis = adjudication.get("confidence_basis")
    if not isinstance(confidence_basis, str) or confidence_basis not in {
            "deterministic_evidence_retained_not_probability", "model_output_not_calibrated"}:
        confidence_basis = ("model_output_not_calibrated" if confidence is not None else
                            "deterministic_evidence_retained_not_probability")
    if confidence_label == "unscored":
        confidence = None
    safe_usage = {}
    for key in ("spent_tokens", "input_tokens", "cached_input_tokens", "output_tokens",
                "duration_ms", "estimated_cost_usd", "reserved_cost_usd"):
        value = trace.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0:
            safe_usage[key] = value
    basis = trace.get("cost_estimate_basis")
    if isinstance(basis, str) and basis in {"provider_usage", "pre_request_reservation", "worst_case_reservation"}:
        safe_usage["cost_estimate_basis"] = basis
    calls = model.get("calls")
    if isinstance(calls, bool) or not isinstance(calls, int) or calls < 0:
        calls = None
    public = {"incident_id": incident_id,
            "status": status,
            "conclusion": root_cause,
            "mode": result.get("mode") if isinstance(result.get("mode"), str) and
                result.get("mode") in {"multi_agent", "multi_agent_degraded"} else "multi_agent_degraded",
            "model_calls": calls,
            "adjudication": {"status": status, "root_cause": root_cause,
                "confidence": confidence,
                "confidence_label": confidence_label, "confidence_basis": confidence_basis,
                "evidence_ids": evidence_ids,
                "ranked_causes": ranked_causes,
                "citation_validation": {key: adjudication.get("citation_validation", {}).get(key)
                    for key in ("all_references_exist", "all_references_support_hypothesis", "valid_count", "independent_sources")}
                    if isinstance(adjudication.get("citation_validation"), dict) else {},
                "approval_required": bool(adjudication.get("approval_required"))},
            "usage": safe_usage}
    if public["mode"] == "multi_agent_degraded":
        events = trace.get("events", [])
        event = next((item for item in events if isinstance(item, dict) and
                      item.get("event") == "graceful_degradation"), {}) if isinstance(events, list) else {}
        phase = event.get("phase")
        if phase not in {"preflight", "multi_agent", "provider_initialization", "expert_collection",
                         "cross_examination", "adjudication_preflight", "adjudication"}:
            phase = "unknown"
        reason = event.get("reason")
        if reason not in {"cost_reservation", "expert_timeout", "expert_failure",
                          "provider_usage_unavailable", "cost_threshold", "no_expert_results"}:
            reason = "other"
        public["degradation"] = {"phase": phase, "reason": reason}
    return public

SERVICE_TOPOLOGY = {
    "gateway": {"orders"}, "orders": {"gateway", "inventory", "payment", "redis", "postgres"},
    "inventory": {"orders"}, "payment": {"orders"},
    "redis": {"orders"}, "postgres": {"orders"},
}


def _topology_component(service: str) -> str | None:
    if service not in SERVICE_TOPOLOGY:
        return None
    seen, pending = set(), [service]
    while pending:
        node = pending.pop()
        if node in seen:
            continue
        seen.add(node)
        pending.extend(SERVICE_TOPOLOGY[node] - seen)
    return min(seen)


@dataclass
class IncidentEnvelope:
    """One root alert plus related alerts observed inside the convergence window."""

    incident_key: str
    incident_id: str
    first_seen_monotonic: float
    last_seen_monotonic: float
    last_seen_at: str
    window_seconds: float
    alerts: list[dict[str, Any]] = field(default_factory=list)
    repeat_count: int = 0

    def public_dict(self) -> dict[str, Any]:
        return {"incident_key": self.incident_key, "incident_id": self.incident_id,
                "alerts": list(self.alerts),
                "alert_count": len(self.alerts), "repeat_count": self.repeat_count,
                "last_seen_at": self.last_seen_at,
                "window_seconds": self.window_seconds}


class AlertConverger:
    def __init__(self, trigger: Callable[[dict[str, Any]], Any], *, window_seconds: float = 60,
                 clock: Callable[[], float] = time.monotonic, max_incidents: int = 4096,
                 update: Callable[[dict[str, Any]], Any] | None = None,
                 wall_clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        if not 1 <= window_seconds <= 300 or max_incidents < 1:
            raise ValueError("invalid alert convergence limits")
        self.trigger = trigger
        self.update = update
        self.window_seconds = window_seconds
        self.clock = clock
        self.wall_clock = wall_clock
        self.max_incidents = max_incidents
        self._active: OrderedDict[str, IncidentEnvelope] = OrderedDict()
        self._lock = threading.RLock()

    @staticmethod
    def _key(payload: dict[str, Any], alert: dict[str, Any]) -> str:
        labels = alert.get("labels")
        labels = labels if isinstance(labels, dict) else {}
        annotations = alert.get("annotations")
        annotations = annotations if isinstance(annotations, dict) else {}
        service = labels.get("service")
        root = (labels.get("root_cause_key") or annotations.get("root_cause_key") or
                labels.get("incident_id") or payload.get("groupKey") or labels.get("alert_group"))
        if not root and not labels.get("alertname"):
            raise ValueError("each alert needs a stable groupKey or alertname")
        component = _topology_component(service) if isinstance(service, str) else None
        identity = (f"topology:{component}:{root}" if component and root else
                    f"isolated:{service}:{labels.get('alertname', 'unknown')}:{root or 'no-root'}")
        if not isinstance(identity, str) or not identity.strip() or len(identity) > 160:
            raise ValueError("each alert needs a stable groupKey or incident/root_cause label")
        return identity.strip()

    @staticmethod
    def _safe_alert(alert: dict[str, Any]) -> dict[str, Any]:
        labels = alert.get("labels", {})
        annotations = alert.get("annotations", {})
        if not isinstance(labels, dict) or not isinstance(annotations, dict):
            raise ValueError("alert labels and annotations must be objects")
        # Keep the short operational envelope only. Never pass arbitrary payload fields downstream.
        safe_labels = {str(k)[:64]: str(v)[:160] for k, v in labels.items()
                       if str(k)[:64] in {"alertname", "service", "severity", "cluster", "incident_id",
                                         "root_cause_key", "alert_group"}}
        safe_annotations = {str(k)[:64]: str(v)[:300] for k, v in annotations.items()
                            if str(k)[:64] in {"summary", "description", "root_cause_key"}}
        status = alert.get("status", "firing")
        if status not in {"firing", "resolved"}:
            raise ValueError("unsupported alert status")
        return {"status": status, "labels": safe_labels, "annotations": safe_annotations,
                "startsAt": str(alert.get("startsAt", ""))[:64],
                "endsAt": str(alert.get("endsAt", ""))[:64]}

    def submit(self, payload: dict[str, Any]) -> dict[str, Any]:
        alerts = payload.get("alerts") if isinstance(payload, dict) else None
        if not isinstance(alerts, list) or not alerts or len(alerts) > 200:
            raise ValueError("Alertmanager payload must contain 1..200 alerts")
        now = self.clock()
        trigger_keys: list[str] = []
        updated_keys: set[str] = set()
        accepted = 0
        coalesced = 0
        rejected = 0
        with self._lock:
            observed_at = self.wall_clock()
            if observed_at.tzinfo is None:
                raise ValueError("wall clock must return timezone-aware datetime")
            observed_text = observed_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            expired = [key for key, value in self._active.items()
                       if now - value.last_seen_monotonic >= self.window_seconds]
            for key in expired:
                del self._active[key]
            for raw in alerts:
                if not isinstance(raw, dict):
                    raise ValueError("alert must be an object")
                alert = self._safe_alert(raw)
                if alert["status"] == "resolved":
                    continue
                key = self._key(payload, raw)
                envelope = self._active.get(key)
                if envelope is None:
                    if len(self._active) >= self.max_incidents:
                        rejected += 1
                        continue
                    envelope = IncidentEnvelope(key, str(uuid.uuid4()), now, now, observed_text,
                                                self.window_seconds)
                    self._active[key] = envelope
                    trigger_keys.append(key)
                else:
                    coalesced += 1
                    envelope.repeat_count += 1
                    envelope.last_seen_monotonic = now
                    envelope.last_seen_at = observed_text
                    updated_keys.add(key)
                if len(envelope.alerts) < 100:
                    envelope.alerts.append(alert)
                accepted += 1
                self._active.move_to_end(key)
            triggers = [self._active[key].public_dict() for key in trigger_keys if key in self._active]
            updates = [self._active[key].public_dict() for key in sorted(updated_keys - set(trigger_keys))
                       if key in self._active]
        # Run the pipeline only after the key is reserved under lock; bursts cannot double-trigger.
        trigger_failures = 0
        for envelope in triggers:
            try:
                self.trigger(envelope)
            except Exception:
                trigger_failures += 1
                with self._lock:
                    current = self._active.get(envelope["incident_key"])
                    if current and current.first_seen_monotonic == now:
                        del self._active[envelope["incident_key"]]
        if self.update is not None:
            for envelope in updates:
                try:
                    self.update(envelope)
                except Exception:
                    trigger_failures += 1
        status = "overloaded" if rejected else "retry" if trigger_failures else "accepted"
        return {"status": status, "accepted_alerts": accepted,
                "coalesced_alerts": coalesced, "pipeline_triggers": len(triggers),
                "pipeline_trigger_failures": trigger_failures, "rejected_alerts": rejected}


def make_handler(converger: AlertConverger, token: str | None = None):
    class AlertHandler(BaseHTTPRequestHandler):
        server_version = "OpsPilotAlertWebhook/1"

        def do_POST(self):
            if self.path != "/alerts/webhook":
                self.send_error(404)
                return
            if token is not None and not hmac.compare_digest(
                    self.headers.get("Authorization", ""), "Bearer " + token):
                self.send_error(401)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if size <= 0 or size > 1_000_000:
                    raise ValueError("request body size is invalid")
                payload = json.loads(self.rfile.read(size))
                result = converger.submit(payload)
            except (ValueError, json.JSONDecodeError) as exc:
                body = json.dumps({"error": str(exc)}, ensure_ascii=False).encode("utf-8")
                self.send_response(400)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = json.dumps(result).encode("utf-8")
            self.send_response(503 if result.get("status") in {"overloaded", "retry"} else 202)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format, *_args):
            return

    return AlertHandler


def consume_jsonl(spool_path: Path, result_path: Path, *,
                  resolver: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
                  strategy: str = "rules", allow_model_egress: bool = False,
                  cost_cap_usd: float | None = None,
                  wall_clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> dict[str, int]:
    """Consume incidents. Rules is default; model egress requires explicit bounded opt-in."""
    if strategy not in {"rules", "multi"}:
        raise ValueError("unsupported investigation strategy")
    if strategy == "multi" and (not allow_model_egress or cost_cap_usd is None or
            isinstance(cost_cap_usd, bool) or not isinstance(cost_cap_usd, (int, float)) or
            not 0 < cost_cap_usd <= 0.50):
        raise ValueError("multi strategy requires explicit model egress and cost cap <= 0.50")
    lock_path = result_path.with_suffix(result_path.suffix + ".lock")
    result_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as lock_file:
        if os.name == "nt":
            import msvcrt
            lock_file.seek(0)
            if lock_file.tell() == 0:
                lock_file.write(b"0")
                lock_file.flush()
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            completed: dict[str, dict[str, Any]] = {}
            if result_path.exists():
                for line in result_path.read_text(encoding="utf-8").splitlines():
                    row = json.loads(line)
                    completed[row["incident_id"]] = row
            counts = {"consumed": 0, "investigated": 0, "abstained": 0,
                      "failed": 0, "duplicates": 0, "deferred": 0}
            if not spool_path.exists():
                return counts
            pending: dict[str, dict[str, Any]] = {}
            for line in spool_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    envelope = json.loads(line)
                except json.JSONDecodeError:
                    counts["failed"] += 1
                    continue
                incident_id = envelope.get("incident_id") if isinstance(envelope, dict) else None
                if not isinstance(incident_id, str) or not incident_id:
                    counts["failed"] += 1
                    continue
                counts["consumed"] += 1
                if incident_id in completed:
                    counts["duplicates"] += 1
                    continue
                previous = pending.get(incident_id)
                if previous is not None:
                    counts["duplicates"] += 1
                    previous_rank = (previous.get("alert_count", 0), previous.get("repeat_count", 0))
                    current_rank = (envelope.get("alert_count", 0), envelope.get("repeat_count", 0))
                    if current_rank < previous_rank:
                        continue
                pending[incident_id] = envelope
            with result_path.open("a", encoding="utf-8") as output:
                now_utc = wall_clock()
                if now_utc.tzinfo is None:
                    raise ValueError("wall clock must return timezone-aware datetime")
                now_utc = now_utc.astimezone(timezone.utc)
                for incident_id, envelope in pending.items():
                    try:
                        last_seen = envelope.get("last_seen_at")
                        window_seconds = envelope.get("window_seconds")
                        if (not isinstance(last_seen, str) or isinstance(window_seconds, bool) or
                                not isinstance(window_seconds, (int, float)) or
                                not 1 <= window_seconds <= 300):
                            counts["failed"] += 1
                            continue
                        last_seen_utc = datetime.fromisoformat(last_seen.replace("Z", "+00:00"))
                        if last_seen_utc.tzinfo is None:
                            counts["failed"] += 1
                            continue
                        quiet_for = (now_utc - last_seen_utc.astimezone(timezone.utc)).total_seconds()
                        if quiet_for < window_seconds:
                            counts["deferred"] += 1
                            continue
                        incident = (resolver(envelope) if resolver else
                                    resolve_live_envelope(envelope,
                                        include_internal_evidence=(strategy == "multi")))
                        if incident is None:
                            raise ValueError("telemetry resolver returned no report")
                        else:
                            report = incident
                            if report.get("source_status", {}).keys() != {"metrics", "logs", "traces", "deployments"}:
                                raise ValueError("live report source inventory invalid")
                            if any(value in {"error", "partial"} for value in report["source_status"].values()):
                                raise OSError("telemetry source unavailable or partial")
                            result = {"incident_id": incident_id, "status": report["status"],
                                      "conclusion": report["root_causes"][0] if report["root_causes"] else None,
                                      "report": {key: value for key, value in report.items()
                                                 if key in {"run_id", "incident_id", "window", "status",
                                                     "root_causes", "confidence", "hypotheses", "source_status",
                                                     "sources", "evidence_refs", "dependency_graph",
                                                     "counter_evidence", "quality", "failures", "partial_failures"}},
                                      "mode": "rules", "model_calls": 0}
                            if strategy == "multi":
                                adapted = (_live_agent_adapter(report)
                                    if all(value == "ok" for value in report["source_status"].values()) else None)
                                if adapted is not None:
                                    from .agents import investigate_multi_agent
                                    incident, baseline = adapted
                                    multi = investigate_multi_agent(incident, baseline,
                                        cost_cap_usd=float(cost_cap_usd))
                                    result = _public_multi_result(multi, incident_id)
                                else:
                                    result["multi_fallback"] = "insufficient_or_invalid_live_evidence"
                            if result["conclusion"] is None:
                                counts["abstained"] += 1
                            else:
                                counts["investigated"] += 1
                        output.write(json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n")
                        output.flush()
                        os.fsync(output.fileno())
                        completed[incident_id] = result
                    except Exception:
                        counts["failed"] += 1
            return counts
        finally:
            if os.name == "nt":
                import msvcrt
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def serve_consumer(spool_path: Path, result_path: Path, *, poll_interval_seconds: float = 2.0,
                   max_error_backoff_seconds: float = 30.0,
                   stop_event: threading.Event | None = None,
                   wait: Callable[[float], bool] | None = None,
                   consume: Callable[[Path, Path], dict[str, int]] | None = None) -> int:
    """Poll durable incident spool with rules only; return completed poll count."""
    if (isinstance(poll_interval_seconds, bool) or not isinstance(poll_interval_seconds, (int, float)) or
            not math.isfinite(poll_interval_seconds) or not 0 < poll_interval_seconds <= 3600):
        raise ValueError("poll interval must be within (0, 3600] seconds")
    if (isinstance(max_error_backoff_seconds, bool) or
            not isinstance(max_error_backoff_seconds, (int, float)) or
            not math.isfinite(max_error_backoff_seconds) or
            not poll_interval_seconds <= max_error_backoff_seconds <= 3600):
        raise ValueError("maximum error backoff must be between poll interval and 3600 seconds")
    stopping = stop_event or threading.Event()
    wait_for_stop = wait or stopping.wait
    failure_streak = 0
    iterations = 0
    while not stopping.is_set():
        iterations += 1
        try:
            counts = (consume(spool_path, result_path) if consume else
                      consume_jsonl(spool_path, result_path, strategy="rules"))
            failed = counts.get("failed", 0) > 0
        except KeyboardInterrupt:
            break
        except Exception:
            failed = True
        if failed:
            failure_streak += 1
            delay = min(max_error_backoff_seconds,
                        poll_interval_seconds * (2 ** min(failure_streak - 1, 20)))
            logging.getLogger(__name__).warning(
                "alert consumer poll failed; retrying after %.3f seconds", delay)
        else:
            failure_streak = 0
            delay = poll_interval_seconds
        try:
            if wait_for_stop(delay):
                break
        except KeyboardInterrupt:
            break
    return iterations


def resolve_live_envelope(envelope: dict[str, Any], *, telemetry: LabTelemetry | None = None,
                          include_internal_evidence: bool = False) -> dict[str, Any]:
    alerts = envelope.get("alerts")
    if not isinstance(alerts, list) or not alerts:
        raise ValueError("incident has no alerts")
    starts = []
    for item in alerts:
        value = item.get("startsAt") if isinstance(item, dict) else None
        if not isinstance(value, str) or not value:
            raise ValueError("alert start timestamp missing")
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("alert start timestamp needs timezone")
        starts.append(parsed.astimezone(timezone.utc))
    lower = min(starts)
    ends = []
    for index, item in enumerate(alerts):
        value = item.get("endsAt")
        if value:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("alert end timestamp needs timezone")
            parsed = parsed.astimezone(timezone.utc)
            # Alertmanager uses year 0001 as the unset endsAt sentinel for firing alerts.
            if parsed.year <= 1:
                continue
            if parsed <= starts[index]:
                raise ValueError("alert end timestamp must follow start timestamp")
            ends.append(parsed)
    upper = max(ends) if ends else max(starts) + timedelta(seconds=60)
    if upper <= lower or (upper - lower).total_seconds() > 24 * 60 * 60:
        raise ValueError("alert time window invalid or exceeds 24 hours")
    start, end = lower.isoformat().replace("+00:00", "Z"), upper.isoformat().replace("+00:00", "Z")
    report = investigate_live(start, end, telemetry=telemetry or LabTelemetry(),
                               include_internal_evidence=include_internal_evidence)
    report["incident_id"] = envelope["incident_id"]
    return report


def serve(converger: AlertConverger, host: str = "127.0.0.1", port: int = 8088,
          token: str | None = None) -> None:
    """Run local webhook intake; production deployments should place it behind authenticated ingress."""
    if host not in {"127.0.0.1", "localhost", "::1"} and not token:
        raise ValueError("a bearer token is required when binding beyond loopback")
    server = ThreadingHTTPServer((host, port), make_handler(converger, token))
    try:
        server.serve_forever()
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Alertmanager webhook to durable incident spool")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--queue", type=Path, default=Path("var/alerts/incidents.jsonl"))
    parser.add_argument("--max-active-incidents", type=int, default=4096)
    parser.add_argument("--consume-once", action="store_true", help="consume queued alerts once using rules and loopback telemetry")
    parser.add_argument("--serve", action="store_true",
                        help="poll queued alerts continuously using rules-only investigation")
    parser.add_argument("--results", type=Path, default=Path("var/alerts/results.jsonl"))
    parser.add_argument("--poll-interval-seconds", type=float, default=2.0)
    parser.add_argument("--error-backoff-max-seconds", type=float, default=30.0)
    parser.add_argument("--strategy", choices=("rules", "multi"), default="rules")
    parser.add_argument("--allow-model-egress", action="store_true")
    parser.add_argument("--cost-cap-usd", type=float)
    args = parser.parse_args(argv)
    queue_path = args.queue.resolve()
    if args.consume_once and args.serve:
        parser.error("--consume-once and --serve cannot be used together")
    if args.max_active_incidents < 1:
        parser.error("--max-active-incidents must be at least 1")
    if args.strategy == "multi" and not args.consume_once:
        parser.error("multi strategy is available only with --consume-once")
    if args.serve:
        if (not math.isfinite(args.poll_interval_seconds) or
                not 0 < args.poll_interval_seconds <= 3600 or
                not math.isfinite(args.error_backoff_max_seconds) or
                not args.poll_interval_seconds <= args.error_backoff_max_seconds <= 3600):
            parser.error("consumer poll/backoff values must satisfy 0 < poll <= max backoff <= 3600")
        stop_event = threading.Event()
        previous_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, lambda *_args: stop_event.set())
        try:
            iterations = serve_consumer(queue_path, args.results.resolve(),
                poll_interval_seconds=args.poll_interval_seconds,
                max_error_backoff_seconds=args.error_backoff_max_seconds,
                stop_event=stop_event)
        except KeyboardInterrupt:
            stop_event.set()
            iterations = 0
        finally:
            signal.signal(signal.SIGTERM, previous_sigterm)
        print(json.dumps({"status": "stopped", "polls": iterations, "strategy": "rules"},
                         ensure_ascii=False))
        return 0
    if args.consume_once:
        try:
            result = consume_jsonl(queue_path, args.results.resolve(), strategy=args.strategy,
                allow_model_egress=args.allow_model_egress, cost_cap_usd=args.cost_cap_usd)
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps(result, ensure_ascii=False))
        return 0
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()

    def enqueue(envelope: dict[str, Any]) -> None:
        line = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
        with lock, queue_path.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    try:
        serve(AlertConverger(enqueue, update=enqueue,
              max_incidents=args.max_active_incidents), args.host, args.port,
              token=os.environ.get("OPSPILOT_ALERT_WEBHOOK_TOKEN"))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

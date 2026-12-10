"""Metrics (latency, failures, confidence, escalations), alerting and post-activation health checks."""
from __future__ import annotations

import json
import logging
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Callable

from .timeutil import ts

log = logging.getLogger("kbpipe.monitor")

COUNTERS = ["queries", "query_errors", "escalations", "injection_blocked", "auth_denied",
            "update_failures", "update_rejected", "activations", "rollbacks", "quarantined", "duplicates",
            "media_requests", "media_rejected", "media_clarifications", "media_queued", "media_failures",
            "media_purged", "media_escalations",
            "tickets_created", "tickets_duplicate", "tickets_split", "tickets_pending_info", "tickets_routed",
            "tickets_queued", "tickets_reassigned", "tickets_sla_warning", "tickets_sla_breach",
            "tickets_escalated", "tickets_reopened", "tickets_incidents", "tickets_info_timeout",
            "rag_queries", "rag_answered", "rag_clarifications", "rag_refusals", "rag_unsupported_claims",
            "rag_injection_removed", "rag_access_filtered", "rag_conflicts_resolved", "rag_ingested",
            "rag_ingest_rejected",
            "sentiment_messages", "sentiment_negative", "sentiment_sarcasm", "sentiment_high_risk", "sentiment_escalations",
            "sentiment_oncall", "sentiment_scheduled", "sentiment_timeouts", "sentiment_due",
            "chat_messages", "chat_clarifications", "chat_sessions_started", "chat_sessions_expired", "chat_sessions_restored",
            "chat_sessions_fresh", "chat_language_switches", "chat_corrections", "chat_handoffs", "chat_purged"]


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    k = max(0, min(len(v) - 1, int(round(p / 100 * (len(v) - 1)))))
    return v[k]


class Monitor:
    def __init__(self, store, clock):
        self.store, self.clock = store, clock

    def record(self, name: str, value: float = 1.0, **labels) -> None:
        self.store.execute("INSERT INTO metrics(ts, name, value, labels) VALUES(?,?,?,?)",
                           (ts(self.clock.now()), name, float(value), json.dumps(labels, sort_keys=True)))

    def record_query(self, latency_ms: float, confidence: float, escalated: bool, error: bool,
                     reason: str = "", source: str = "traffic") -> None:
        self.record("query_latency_ms", latency_ms, source=source)
        self.record("query_confidence", confidence, source=source)
        self.record("query_escalated", 1.0 if escalated else 0.0, source=source, reason=reason)
        self.record("query_error", 1.0 if error else 0.0, source=source)

    def _values(self, name: str, since: str | None, source: str | None = None) -> list[float]:
        sql, params = "SELECT value, labels FROM metrics WHERE name=?", [name]
        if since:
            sql += " AND ts>=?"
            params.append(since)
        rows = self.store.query(sql, tuple(params))
        if source:
            rows = [r for r in rows if json.loads(r["labels"]).get("source") == source]
        return [r["value"] for r in rows]

    def count(self, name: str, since: str | None = None) -> int:
        sql, params = "SELECT COALESCE(SUM(value),0) AS n FROM metrics WHERE name=?", [name]
        if since:
            sql += " AND ts>=?"
            params.append(since)
        return int(self.store.one(sql, tuple(params))["n"])

    def summary(self, since: str | None = None, source: str | None = None) -> dict:
        lat = self._values("query_latency_ms", since, source)
        conf = self._values("query_confidence", since, source)
        esc = self._values("query_escalated", since, source)
        err = self._values("query_error", since, source)
        n = len(lat)
        return {
            "queries": n,
            "latency_p50_ms": round(_pct(lat, 50), 1),
            "latency_p95_ms": round(_pct(lat, 95), 1),
            "error_rate": round(sum(err) / len(err), 4) if err else 0.0,
            "avg_confidence": round(sum(conf) / len(conf), 4) if conf else 0.0,
            "escalation_rate": round(sum(esc) / len(esc), 4) if esc else 0.0,
            **{f"{c}_total": self.count(c, since) for c in COUNTERS[3:]},
        }

    def prometheus(self, active_version: int | None) -> str:
        s = self.summary(source="traffic")
        lines = [
            "# TYPE kb_active_version gauge", f"kb_active_version {active_version or 0}",
            "# TYPE kb_queries_total counter", f"kb_queries_total {s['queries']}",
            "# TYPE kb_query_latency_ms gauge",
            f'kb_query_latency_ms{{quantile="0.5"}} {s["latency_p50_ms"]}',
            f'kb_query_latency_ms{{quantile="0.95"}} {s["latency_p95_ms"]}',
            "# TYPE kb_query_error_rate gauge", f"kb_query_error_rate {s['error_rate']}",
            "# TYPE kb_avg_confidence gauge", f"kb_avg_confidence {s['avg_confidence']}",
            "# TYPE kb_escalation_rate gauge", f"kb_escalation_rate {s['escalation_rate']}",
        ]
        for c in COUNTERS[3:]:
            lines += [f"# TYPE kb_{c}_total counter", f"kb_{c}_total {s[c + '_total']}"]
        return "\n".join(lines) + "\n"


class AlertManager:
    """Persists alerts and fans out to sinks (log by default; webhook optional)."""

    def __init__(self, store, clock, sinks: list[Callable[[dict], None]] | None = None):
        self.store, self.clock = store, clock
        self.sinks = list(sinks or [])

    def fire(self, severity: str, event: str, message: str) -> None:
        alert = {"ts": ts(self.clock.now()), "severity": severity, "event": event, "message": message}
        self.store.execute("INSERT INTO alerts(ts, severity, event, message) VALUES(?,?,?,?)",
                           (alert["ts"], severity, event, message))
        getattr(log, {"critical": "critical", "warning": "warning"}.get(severity, "info"))(
            "ALERT [%s] %s: %s", severity, event, message)
        for sink in self.sinks:
            try:
                sink(alert)
            except Exception as exc:  # noqa: BLE001 - alerting must never break the pipeline
                log.error("alert sink failed: %s", exc)


def webhook_sink(url: str, timeout: float = 5.0) -> Callable[[dict], None]:
    def send(alert: dict) -> None:
        req = urllib.request.Request(url, data=json.dumps(alert).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=timeout).close()
    return send


@dataclass
class HealthResult:
    ok: bool
    reasons: list = field(default_factory=list)
    stats: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


class HealthChecker:
    """Combines synthetic probes against the live version with real traffic since activation."""

    def __init__(self, cfg, monitor: Monitor, probe_fn: Callable[[], list[dict]]):
        self.cfg, self.monitor, self.probe_fn = cfg, monitor, probe_fn

    def check(self, since: str) -> HealthResult:
        try:
            probes = self.probe_fn()
        except Exception as exc:  # noqa: BLE001 - an exploding probe is an outage
            return HealthResult(False, [f"probe failure: {exc}"])
        for p in probes:
            self.monitor.record_query(p["latency_ms"], p["confidence"], p["escalated"], p["error"],
                                      p.get("reason", ""), source="probe")
        stats = self.monitor.summary(since=since)  # probes + traffic since activation
        reasons = []
        if stats["queries"] < 1:
            reasons.append("no health samples")
        if stats["error_rate"] > self.cfg.max_error_rate:
            reasons.append(f"error rate {stats['error_rate']:.1%} > {self.cfg.max_error_rate:.1%}")
        if stats["latency_p95_ms"] > self.cfg.max_p95_latency_ms:
            reasons.append(f"p95 latency {stats['latency_p95_ms']}ms > {self.cfg.max_p95_latency_ms}ms")
        if stats["queries"] >= self.cfg.health_min_samples:
            if stats["avg_confidence"] < self.cfg.min_avg_confidence:
                reasons.append(f"avg confidence {stats['avg_confidence']:.2f} < {self.cfg.min_avg_confidence}")
            if stats["escalation_rate"] > self.cfg.max_escalation_rate:
                reasons.append(f"escalation rate {stats['escalation_rate']:.1%} > {self.cfg.max_escalation_rate:.1%}")
        return HealthResult(not reasons, reasons, stats)


class Timer:
    def __enter__(self):
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, *exc):
        self.ms = (time.perf_counter() - self.t0) * 1000
        return False

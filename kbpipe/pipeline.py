"""Orchestrator: schedule -> ingest -> build -> quality gate -> maintenance-window activation -> health watch
-> automatic rollback. Driven by `tick()`, so it is deterministic under a FakeClock."""
from __future__ import annotations

import fcntl
import json
import logging
import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Callable

from .clock import SystemClock
from .engine import UNAVAILABLE, AnswerEngine, EvalResult, evaluate, load_golden, quality_gate
from .ingest import Ingestor
from .monitor import AlertManager, HealthChecker, Monitor, Timer
from .security import (SYSTEM, AccessController, AuthError, InjectionDetector, Principal,
                       SensitiveDataMasker)
from .store import SnapshotStore, Store
from .timeutil import in_window, next_window_start, parse_hhmm, parse_ts, ts

log = logging.getLogger("kbpipe.pipeline")

# job statuses
PENDING, RUNNING, RETRY_WAIT = "pending", "running", "retry_wait"
AWAITING_WINDOW, MONITORING, STABLE = "awaiting_window", "monitoring", "stable"
NOOP, REJECTED, FAILED, SUPERSEDED, ROLLED_BACK = "noop", "rejected", "failed", "superseded", "rolled_back"


class PipelineBusy(RuntimeError):
    pass


class Pipeline:
    def __init__(self, cfg, clock=None, alert_sinks=None, generator=None):
        self.cfg = cfg
        self.clock = clock or SystemClock()
        self.store = Store(cfg.state_path)
        self.snapshots = SnapshotStore(cfg.state_path)
        self.masker = SensitiveDataMasker()
        self.injector = InjectionDetector()
        self.access = AccessController(self.store, self.clock, cfg)
        self.monitor = Monitor(self.store, self.clock)
        self.alerts = AlertManager(self.store, self.clock, alert_sinks)
        self.ingestor = Ingestor(cfg, self.store, self.masker, self.injector, self.clock)
        self.health = HealthChecker(cfg, self.monitor, self._probe)
        self.generator = generator
        self.faults: dict[str, Exception] = {}  # chaos hooks: build | activate | probe | serve
        self._engine_cache: tuple[int, AnswerEngine] | None = None
        self.events: list[str] = []
        from .media.vault import UploadVault
        self.vault = UploadVault(cfg, self.store, self.clock)   # stdlib-only: retention never depends on OCR
        self._media = None
        self._tickets = None
        self._assistant = None
        self._sentiment = None
        self._chat = None
        self._saas = None
        self._order_lookup = None
        self._media_engine = None                               # tests/hosts may inject an OCR engine
        self._media_scanner = None
        self.rag_generator = None                               # optional LLM hook: (question, evidences) -> text
        self.rag_embedder = None                                # optional (question, texts) -> [similarity]

    # ------------------------------------------------------------------ helpers
    def _now_local(self, now: datetime) -> datetime:
        return now.astimezone(self.cfg.tz)

    def _event(self, msg: str) -> None:
        stamp = self._now_local(self.clock.now()).strftime("%Y-%m-%d %H:%M")
        self.events.append(f"{stamp} {msg}")
        log.info(msg)

    def _fault(self, point: str) -> None:
        exc = self.faults.get(point)
        if exc is not None:
            raise exc

    def _engine_for(self, vid: int) -> AnswerEngine:
        if self._engine_cache and self._engine_cache[0] == vid:
            return self._engine_cache[1]
        _, chunks = self.snapshots.load(vid)
        kw = {"generator": self.generator} if self.generator else {}
        eng = AnswerEngine(chunks, self.cfg, self.masker, self.injector, **kw)
        self._engine_cache = (vid, eng)
        return eng

    def _build_engine(self, chunks) -> AnswerEngine:
        kw = {"generator": self.generator} if self.generator else {}
        return AnswerEngine(chunks, self.cfg, self.masker, self.injector, **kw)

    def _set_version(self, vid: int, **fields) -> None:
        sets = ", ".join(f"{k}=?" for k in fields)
        self.store.execute(f"UPDATE versions SET {sets} WHERE id=?", (*fields.values(), vid))

    def _set_job(self, jid: int, **fields) -> None:
        fields["updated_at"] = ts(self.clock.now())
        sets = ", ".join(f"{k}=?" for k in fields)
        self.store.execute(f"UPDATE jobs SET {sets} WHERE id=?", (*fields.values(), jid))

    @contextmanager
    def _lock(self):
        """Process-level lock: two schedulers on the same state never act concurrently."""
        path = self.cfg.state_path / "pipeline.lock"
        fh = open(path, "a+")
        try:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise PipelineBusy("another pipeline process holds the lock") from exc
            yield
        finally:
            try:
                fcntl.flock(fh, fcntl.LOCK_UN)
            finally:
                fh.close()

    # ------------------------------------------------------------------ multimodal service
    @property
    def media(self):
        """Lazily built so the core KB pipeline runs without OCR dependencies installed."""
        if self._media is None:
            from .media.service import MediaService
            self._media = MediaService(self, engine=self._media_engine, scanner=self._media_scanner)
        return self._media

    @property
    def assistant(self):
        """Versioned, access-controlled RAG assistant (kbpipe.rag)."""
        if self._assistant is None:
            from .rag.service import KnowledgeAssistant
            self._assistant = KnowledgeAssistant(self, generator=self.rag_generator, embedder=self.rag_embedder)
        return self._assistant

    @property
    def sentiment(self):
        """Multilingual sentiment analysis, tone adaptation and escalation (kbpipe.sentiment)."""
        if self._sentiment is None:
            from .sentiment.service import SentimentService
            self._sentiment = SentimentService(self)
        return self._sentiment

    @property
    def saas(self):
        """Multi-tenant platform kernel (kbpipe.saas): organisations, sessions, tenants."""
        if self._saas is None:
            from .saas.core import Platform
            from .saas.jobs import register
            self._saas = Platform(self.store, self.clock, self.masker, self.injector, self.store.state_dir)
            register(self._saas)
        return self._saas

    @property
    def chat(self):
        """Multilingual conversation sessions (kbpipe.chat)."""
        if self._chat is None:
            from .chat.service import ChatService
            self._chat = ChatService(self)
        return self._chat

    def _chat_housekeeping(self) -> None:
        if not self.cfg.chat_enabled and self._chat is None:
            return
        try:
            self.chat.tick()
        except Exception as exc:  # noqa: BLE001 - must never break the KB scheduler
            log.error("chat tick failed: %s", self.masker(str(exc)))

    def _sentiment_housekeeping(self) -> None:
        if not self.cfg.sentiment_enabled and self._sentiment is None:
            return
        try:
            self.sentiment.tick()
        except Exception as exc:  # noqa: BLE001 - must never break the KB scheduler
            log.error("sentiment tick failed: %s", self.masker(str(exc)))

    @property
    def tickets(self):
        if self._tickets is None:
            from .tickets.service import TicketService
            self._tickets = TicketService(self, order_lookup=self._order_lookup)
        return self._tickets

    def _ticket_housekeeping(self) -> None:
        if not self.cfg.tickets_enabled and self._tickets is None:
            return
        try:
            self.tickets.tick()
        except Exception as exc:  # noqa: BLE001 - ticket trouble must never break the KB scheduler
            log.error("ticket tick failed: %s", self.masker(str(exc)))

    def _media_housekeeping(self) -> None:
        """Retention is enforced even if OCR is unavailable; queued jobs are dispatched without blocking."""
        purged = self.vault.purge_expired()
        if purged:
            self.monitor.record("media_purged", len(purged))
        if not self.cfg.media_enabled:
            return
        if self._media is None and not self.store.one("SELECT 1 AS x FROM media_jobs WHERE status='queued' LIMIT 1"):
            return
        try:
            self.media.dispatch()
        except Exception as exc:  # noqa: BLE001 - OCR outage must never break the KB scheduler
            log.error("media dispatch failed: %s", self.masker(str(exc)))

    # ------------------------------------------------------------------ main loop
    def tick(self) -> None:
        with self._lock():
            now = self.clock.now()
            self._monitor_deployments(now)   # rollbacks first: protect users before anything else
            self._schedule(now)
            self._run_due_builds(now)
            self._activate(now)
            self._media_housekeeping()
            self._ticket_housekeeping()
            self._sentiment_housekeeping()
            self._chat_housekeeping()

    def run_forever(self, stop: Callable[[], bool] = lambda: False) -> None:  # pragma: no cover
        import time
        while not stop():
            try:
                self.tick()
            except PipelineBusy:
                log.warning("tick skipped: pipeline busy")
            except Exception:  # noqa: BLE001 - the daemon must survive anything
                log.exception("tick crashed")
                self.monitor.record("update_failures")
            time.sleep(self.cfg.tick_interval_seconds)

    # ------------------------------------------------------------------ scheduling
    def _schedule(self, now: datetime) -> None:
        local = self._now_local(now)
        day = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"][local.weekday()]
        if day not in self.cfg.schedule_days:
            return
        st = parse_hhmm(self.cfg.schedule_time)
        due_local = local.replace(hour=st.hour, minute=st.minute, second=0, microsecond=0)
        if local < due_local:
            return
        if local - due_local > timedelta(minutes=self.cfg.misfire_grace_minutes):
            return  # missed by too much; wait for the next scheduled run
        key = f"scheduled:{due_local.date().isoformat()}:{self.cfg.schedule_time}"
        if self.store.one("SELECT 1 AS x FROM jobs WHERE key=?", (key,)):
            return
        self._create_job(key, "schedule", due_local)
        self._event(f"scheduled update created ({key})")

    def _create_job(self, key: str, trigger: str, when: datetime) -> int:
        now = ts(self.clock.now())
        cur = self.store.execute(
            "INSERT INTO jobs(key, trigger, phase, status, scheduled_for, attempts, next_attempt_at, "
            "created_at, updated_at) VALUES(?,?,?,?,?,0,?,?,?)",
            (key, trigger, "build", PENDING, ts(when), ts(when), now, now))
        return cur.lastrowid

    def trigger_update(self, token: str, client_id: str = "cli") -> int:
        p = self.access.authorize(token, "kb:update", client_id, "update")
        now = self.clock.now()
        jid = self._create_job(f"manual:{ts(now)}:{p.name}:{uuid.uuid4().hex[:8]}", f"manual:{p.name}", now)
        self._event(f"manual update job {jid} requested by {p.name}")
        return jid

    # ------------------------------------------------------------------ build + gate
    def _run_due_builds(self, now: datetime) -> None:
        jobs = self.store.query(
            "SELECT * FROM jobs WHERE phase='build' AND status IN (?,?) AND next_attempt_at<=? ORDER BY id",
            (PENDING, RETRY_WAIT, ts(now)))
        for job in jobs:
            self._build(job, now)

    def _build(self, job: dict, now: datetime) -> None:
        jid, attempt = job["id"], job["attempts"] + 1
        self._set_job(jid, status=RUNNING, attempts=attempt)
        self._event(f"job {jid}: build attempt {attempt}")
        vid = None
        try:
            self._fault("build")
            base_vid = self.store.active_version()
            base_manifest, base_chunks = self.snapshots.load(base_vid) if base_vid else ({}, [])
            golden = load_golden(self.cfg.eval_path)  # fail early: never build what we can't test
            manifest, chunks, report = self.ingestor.run(base_manifest, base_chunks)
            if report.quarantined:
                self.monitor.record("quarantined", len(report.quarantined))
                self.alerts.fire("warning", "quarantine",
                                 f"{len(report.quarantined)} file(s) quarantined: " +
                                 "; ".join(f"{q['path']} ({q['reason']})" for q in report.quarantined))
            if report.duplicates:
                self.monitor.record("duplicates", len(report.duplicates))
            if not report.has_changes:
                self._set_job(jid, status=NOOP, last_error=None)
                self._event(f"job {jid}: no new or modified documents - nothing to do")
                return
            pending = self.store.one(
                "SELECT candidate_version AS v FROM jobs WHERE phase='activate' AND status IN (?,?) "
                "AND base_version IS ? ORDER BY candidate_version DESC LIMIT 1", (AWAITING_WINDOW, RETRY_WAIT, base_vid))
            if pending and self.snapshots.exists(pending["v"]):
                pm, _ = self.snapshots.load(pending["v"])
                if {k: v["sha256"] for k, v in pm.items()} == {k: v["sha256"] for k, v in manifest.items()}:
                    self._set_job(jid, status=NOOP, last_error=None)
                    self._event(f"job {jid}: identical to approved v{pending['v']} awaiting the window - skipped")
                    return
            cur = self.store.execute(
                "INSERT INTO versions(created_at, status, parent_id, job_id, doc_count, chunk_count, report_json) "
                "VALUES(?,?,?,?,?,?,?)", (ts(now), "building", base_vid, jid, len(manifest), len(chunks),
                                          json.dumps(report.to_dict())))
            vid = cur.lastrowid
            self.snapshots.write(vid, manifest, chunks, report.to_dict())

            cand = evaluate(self._build_engine(chunks), golden)
            base = evaluate(self._engine_for(base_vid), golden) if base_vid else None
            ok, reasons = quality_gate(cand, base, self.cfg)
            self._set_version(vid, eval_json=json.dumps({
                "candidate": cand.to_dict(), "baseline": base.to_dict() if base else None, "reasons": reasons}))
            if not ok:
                self._set_version(vid, status="rejected", notes="; ".join(reasons))
                self._set_job(jid, status=REJECTED, candidate_version=vid, base_version=base_vid,
                              last_error="; ".join(reasons))
                self.monitor.record("update_rejected")
                self.alerts.fire("warning", "update_rejected", f"v{vid} rejected: {'; '.join(reasons)}")
                self._event(f"job {jid}: v{vid} REJECTED by quality gate ({'; '.join(reasons)})")
                return
            self._set_version(vid, status="approved")
            self._set_job(jid, status=AWAITING_WINDOW, phase="activate", attempts=0, last_error=None,
                          candidate_version=vid, base_version=base_vid, next_attempt_at=ts(now))
            self._event(f"job {jid}: v{vid} approved (accuracy {cand.accuracy:.0%}, grounding "
                        f"{cand.grounding:.0%}); waiting for maintenance window")
        except Exception as exc:  # noqa: BLE001
            if vid is not None:
                self._set_version(vid, status="failed", notes=str(exc)[:500])
            self._handle_failure(job | {"attempts": attempt}, now, exc, phase="build")

    def _handle_failure(self, job: dict, now: datetime, exc: Exception, phase: str) -> None:
        jid, attempts = job["id"], job["attempts"]
        delays = self.cfg.retry_delays_minutes
        err = self.masker(f"{type(exc).__name__}: {exc}")[:1000]
        self.monitor.record("update_failures", phase=phase)
        if attempts <= len(delays):
            nxt = now + timedelta(minutes=int(delays[attempts - 1]))
            self._set_job(jid, status=RETRY_WAIT, phase=phase, last_error=err, next_attempt_at=ts(nxt))
            self.alerts.fire("warning", f"{phase}_failed",
                             f"job {jid} attempt {attempts} failed ({err}); retry in {delays[attempts - 1]} min")
            self._event(f"job {jid}: {phase} attempt {attempts} FAILED ({err}); "
                        f"retry at {self._now_local(nxt):%H:%M}")
        else:
            self._set_job(jid, status=FAILED, phase=phase, last_error=err, next_attempt_at=None)
            self.alerts.fire("critical", f"{phase}_failed_permanently",
                             f"job {jid} failed after {attempts} attempts: {err}")
            self._event(f"job {jid}: {phase} FAILED permanently after {attempts} attempts")

    # ------------------------------------------------------------------ activation
    def in_maintenance_window(self, now: datetime | None = None) -> bool:
        now = now or self.clock.now()
        return in_window(self._now_local(now), parse_hhmm(self.cfg.maintenance_window_start),
                         parse_hhmm(self.cfg.maintenance_window_end))

    def _activate(self, now: datetime) -> None:
        if self.store.one("SELECT 1 AS x FROM deployments WHERE status=?", (MONITORING,)):
            return  # one deployment at a time
        ready = self.store.query(
            "SELECT * FROM jobs WHERE phase='activate' AND status IN (?,?) AND next_attempt_at<=? "
            "ORDER BY candidate_version DESC", (AWAITING_WINDOW, RETRY_WAIT, ts(now)))
        if not ready:
            return
        if not self.in_maintenance_window(now):
            return
        job, older = ready[0], ready[1:]
        for o in older:  # a newer approved build supersedes older ones
            self._set_job(o["id"], status=SUPERSEDED)
            self._set_version(o["candidate_version"], status="superseded")
            self._event(f"job {o['id']}: v{o['candidate_version']} superseded by v{job['candidate_version']}")
        vid, jid = job["candidate_version"], job["id"]
        active = self.store.active_version()
        if job["base_version"] != active:
            # the KB changed underneath this candidate (e.g. manual rollback) - rebuild instead
            self._set_version(vid, status="superseded", notes="stale base; rebuilt")
            self._set_job(jid, phase="build", status=PENDING, attempts=0, next_attempt_at=ts(now),
                          candidate_version=None)
            self._event(f"job {jid}: v{vid} built on stale base v{job['base_version']}; rebuilding")
            return
        attempt = job["attempts"] + 1
        self._set_job(jid, attempts=attempt)
        try:
            self._fault("activate")
            engine = self._build_engine(self.snapshots.load(vid)[1])  # smoke test before switching
            golden = load_golden(self.cfg.eval_path)
            probe_q = next((g["question"] for g in golden if g.get("expected_source")), golden[0]["question"])
            engine.answer(probe_q)
            with self.store.tx():
                self.store.set_active_version(vid)
                self._set_version(vid, status="active", activated_at=ts(now))
                if active:
                    self._set_version(active, status="standby")
                self.store.execute(
                    "INSERT INTO deployments(version_id, previous_version_id, job_id, activated_at, "
                    "health_deadline, status) VALUES(?,?,?,?,?,?)",
                    (vid, active, jid, ts(now),
                     ts(now + timedelta(minutes=self.cfg.health_check_window_minutes)), MONITORING))
                self._set_job(jid, status=MONITORING, last_error=None)
            self._engine_cache = None
            self.monitor.record("activations")
            self.alerts.fire("info", "activated", f"v{vid} activated (previous v{active})")
            self._event(f"job {jid}: v{vid} ACTIVATED in maintenance window; "
                        f"health watch for {self.cfg.health_check_window_minutes} min")
        except Exception as exc:  # noqa: BLE001
            if self.store.active_version() != active:
                self.store.set_active_version(active)
            self._handle_failure(job | {"attempts": attempt}, now, exc, phase="activate")

    # ------------------------------------------------------------------ health + rollback
    def _probe(self) -> list[dict]:
        self._fault("probe")
        vid = self.store.active_version()
        if vid is None:
            raise RuntimeError("no active version")
        engine = self._engine_for(vid)
        golden = [g for g in load_golden(self.cfg.eval_path) if g.get("expected_source")][:5]
        out = []
        for g in golden:
            err = False
            with Timer() as t:
                try:
                    self._fault("serve")
                    a = engine.answer(g["question"])
                except Exception:  # noqa: BLE001
                    a, err = None, True
            out.append({"latency_ms": t.ms, "confidence": a.confidence if a else 0.0,
                        "escalated": a.escalated if a else True, "error": err,
                        "reason": a.reason if a else "error"})
        return out

    def _monitor_deployments(self, now: datetime) -> None:
        for dep in self.store.query("SELECT * FROM deployments WHERE status=?", (MONITORING,)):
            result = self.health.check(dep["activated_at"])
            self.store.execute("UPDATE deployments SET checks=checks+1, detail=? WHERE id=?",
                               (json.dumps(result.to_dict()), dep["id"]))
            if not result.ok:
                self._rollback_deployment(dep, now, "; ".join(result.reasons))
            elif now >= parse_ts(dep["health_deadline"]):
                with self.store.tx():
                    self.store.execute("UPDATE deployments SET status=?, ended_at=? WHERE id=?",
                                       (STABLE, ts(now), dep["id"]))
                    self._set_job(dep["job_id"], status=STABLE)
                    if dep["previous_version_id"]:
                        self._set_version(dep["previous_version_id"], status="superseded")
                self._event(f"v{dep['version_id']} passed {self.cfg.health_check_window_minutes}-min "
                            f"health watch - STABLE")
                self._prune()

    def _rollback_deployment(self, dep: dict, now: datetime, reason: str) -> None:
        prev, bad = dep["previous_version_id"], dep["version_id"]
        with self.store.tx():
            self.store.set_active_version(prev)
            self._set_version(bad, status="rolled_back", notes=reason[:500])
            if prev:
                self._set_version(prev, status="active")
            self.store.execute("UPDATE deployments SET status=?, ended_at=? WHERE id=?",
                               (ROLLED_BACK, ts(now), dep["id"]))
            self._set_job(dep["job_id"], status=ROLLED_BACK, last_error=reason[:1000])
        self._engine_cache = None
        self.monitor.record("rollbacks", reason="health")
        self.alerts.fire("critical", "auto_rollback",
                         f"v{bad} failed health checks ({reason}); rolled back to "
                         f"{'v' + str(prev) if prev else 'no version (KB disabled)'}")
        self._event(f"v{bad} FAILED health check ({reason}) -> AUTO-ROLLBACK to v{prev}")

    def rollback(self, token: str, to_version: int | None = None, client_id: str = "cli",
                 reason: str = "manual") -> int | None:
        p = self.access.authorize(token, "kb:rollback", client_id, f"version:{to_version}")
        with self._lock():
            current = self.store.active_version()
            if to_version is None:
                row = self.store.one("SELECT previous_version_id AS v FROM deployments "
                                     "WHERE version_id=? ORDER BY id DESC LIMIT 1", (current,))
                to_version = row["v"] if row else None
                if to_version is None:
                    raise ValueError("no previous version to roll back to")
            v = self.store.one("SELECT status FROM versions WHERE id=?", (to_version,))
            if not v or not self.snapshots.exists(to_version):
                raise ValueError(f"version {to_version} does not exist")
            if v["status"] in ("rejected", "failed", "building"):
                raise ValueError(f"version {to_version} is '{v['status']}' and cannot be activated")
            now = self.clock.now()
            with self.store.tx():
                for dep in self.store.query("SELECT id, job_id FROM deployments WHERE status=?", (MONITORING,)):
                    self.store.execute("UPDATE deployments SET status=?, ended_at=? WHERE id=?",
                                       (ROLLED_BACK, ts(now), dep["id"]))
                    self._set_job(dep["job_id"], status=ROLLED_BACK, last_error=f"manual rollback by {p.name}")
                self.store.set_active_version(to_version)
                self._set_version(to_version, status="active", activated_at=ts(now))
                if current and current != to_version:
                    self._set_version(current, status="rolled_back", notes=f"{reason} by {p.name}")
            self._engine_cache = None
            self.monitor.record("rollbacks", reason="manual")
            self.alerts.fire("warning", "manual_rollback", f"{p.name} rolled back v{current} -> v{to_version}")
            self._event(f"manual rollback by {p.name}: v{current} -> v{to_version}")
            return to_version

    def _prune(self) -> None:
        keep = self.cfg.keep_versions
        protected = {self.store.active_version()} | {
            r["previous_version_id"] for r in self.store.query("SELECT previous_version_id FROM deployments "
                                                               "ORDER BY id DESC LIMIT 3")}
        rows = self.store.query("SELECT id FROM versions ORDER BY id DESC")
        for r in rows[keep:]:
            if r["id"] not in protected and self.snapshots.exists(r["id"]):
                self.snapshots.delete(r["id"])
                self._set_version(r["id"], notes="snapshot pruned")

    # ------------------------------------------------------------------ serving
    def ask(self, token: str, question: str, client_id: str = "unknown") -> dict:
        """Chatbot entry point: auth -> injection filter -> grounded answer -> masking -> metrics."""
        try:
            principal = self.access.authorize(token, "kb:query", client_id, "query")
        except AuthError:
            self.monitor.record("auth_denied")
            raise
        return self.answer_question(question, principal.name, client_id)

    def answer_question(self, question: str, actor: str, client_id: str = "unknown") -> dict:
        """Authorisation-free core used by `ask` and by the media service (which has already authorised)."""
        question = (question or "")[:2000]
        error, ans = False, None
        with Timer() as t:
            try:
                self._fault("serve")
                vid = self.store.active_version()
                if vid is None:
                    raise RuntimeError("no active knowledge base version")
                ans = self._engine_for(vid).answer(question)
            except Exception as exc:  # noqa: BLE001 - outage: degrade to human handoff
                error = True
                log.error("serving error: %s", self.masker(str(exc)))
        if ans is None:
            from .engine import Answer
            ans = Answer(UNAVAILABLE, escalated=True, reason="service_error")
        if ans.reason == "prompt_injection":
            self.monitor.record("injection_blocked")
            self.access.audit(actor, client_id, "security.prompt_injection", "query", "blocked",
                              {"query": self.masker(question)[:300]})
        self.monitor.record_query(t.ms, ans.confidence, ans.escalated, error, ans.reason)
        if ans.escalated:
            self.monitor.record("escalations", reason=ans.reason)
        out = ans.public()
        out["version"] = self.store.active_version()
        out["latency_ms"] = round(t.ms, 2)
        return out

    # ------------------------------------------------------------------ reporting
    def status(self, token: str, client_id: str = "cli") -> dict:
        self.access.authorize(token, "kb:read", client_id, "status")
        return self.status_unchecked()

    def status_unchecked(self) -> dict:
        now = self.clock.now()
        local = self._now_local(now)
        nws = next_window_start(local, parse_hhmm(self.cfg.maintenance_window_start),
                                parse_hhmm(self.cfg.maintenance_window_end))
        return {
            "now": local.isoformat(timespec="minutes"),
            "active_version": self.store.active_version(),
            "in_maintenance_window": self.in_maintenance_window(now),
            "next_window_start": nws.isoformat(timespec="minutes"),
            "versions": self.store.query("SELECT id, status, parent_id, doc_count, chunk_count, created_at, "
                                         "activated_at, notes FROM versions ORDER BY id DESC LIMIT 10"),
            "jobs": self.store.query("SELECT id, trigger, phase, status, attempts, next_attempt_at, "
                                     "candidate_version, last_error FROM jobs ORDER BY id DESC LIMIT 10"),
            "deployments": self.store.query("SELECT * FROM deployments ORDER BY id DESC LIMIT 5"),
            "quarantine": self.store.query("SELECT path, reason, ts FROM quarantine ORDER BY id DESC LIMIT 20"),
            "duplicates": self.store.query("SELECT path, duplicate_of, kind, similarity FROM duplicates "
                                           "ORDER BY id DESC LIMIT 20"),
            "alerts": self.store.query("SELECT ts, severity, event, message FROM alerts ORDER BY id DESC LIMIT 10"),
            "metrics": self.monitor.summary(source="traffic"),
        }

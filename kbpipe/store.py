"""Durable state: SQLite (WAL) for metadata + immutable on-disk snapshots for each KB version."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS users (
    name TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, role TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, status TEXT, parent_id INTEGER,
    job_id INTEGER, doc_count INTEGER, chunk_count INTEGER, eval_json TEXT, report_json TEXT,
    activated_at TEXT, notes TEXT);
CREATE TABLE IF NOT EXISTS quarantine (
    id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT, sha256 TEXT, reason TEXT,
    stored_path TEXT, ts TEXT, UNIQUE(path, sha256));
CREATE TABLE IF NOT EXISTS duplicates (
    id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT, sha256 TEXT, duplicate_of TEXT,
    kind TEXT, similarity REAL, ts TEXT, UNIQUE(path, sha256));
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT UNIQUE, trigger TEXT, phase TEXT,
    status TEXT, scheduled_for TEXT, attempts INTEGER DEFAULT 0, next_attempt_at TEXT,
    last_error TEXT, candidate_version INTEGER, base_version INTEGER,
    created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS deployments (
    id INTEGER PRIMARY KEY AUTOINCREMENT, version_id INTEGER, previous_version_id INTEGER,
    job_id INTEGER, activated_at TEXT, health_deadline TEXT, status TEXT,
    checks INTEGER DEFAULT 0, detail TEXT, ended_at TEXT);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, actor TEXT, client_id TEXT, action TEXT,
    resource TEXT, outcome TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, name TEXT, value REAL, labels TEXT);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, severity TEXT, event TEXT, message TEXT);
CREATE TABLE IF NOT EXISTS auth_failures (client_id TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS media_cases (
    case_id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, created_at TEXT, updated_at TEXT,
    status TEXT, rounds INTEGER DEFAULT 0, claims_json TEXT, summary_json TEXT, intent TEXT);
CREATE TABLE IF NOT EXISTS media_uploads (
    upload_id TEXT PRIMARY KEY, case_id TEXT, customer_id TEXT, created_at TEXT, size INTEGER,
    media_type TEXT, sha256 TEXT, path TEXT, status TEXT, deleted_at TEXT, delete_reason TEXT);
CREATE TABLE IF NOT EXISTS media_jobs (
    job_id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT, customer_id TEXT, upload_ids TEXT,
    message TEXT, status TEXT, attempts INTEGER DEFAULT 0, next_attempt_at TEXT, created_at TEXT,
    started_at TEXT, finished_at TEXT, error TEXT, result_json TEXT);
CREATE TABLE IF NOT EXISTS media_results (
    job_id INTEGER, upload_id TEXT, case_id TEXT, status TEXT, reason TEXT, quality_json TEXT,
    fields_json TEXT, warnings_json TEXT, sensitive_json TEXT, created_at TEXT,
    PRIMARY KEY(job_id, upload_id));
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, customer_id TEXT, case_id TEXT, kind TEXT, message TEXT);
CREATE TABLE IF NOT EXISTS media_strikes (customer_id TEXT, ts TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS media_submissions (customer_id TEXT, ts TEXT);
CREATE INDEX IF NOT EXISTS ix_media_jobs_status ON media_jobs(status, next_attempt_at);
CREATE INDEX IF NOT EXISTS ix_media_uploads_status ON media_uploads(status, created_at);
CREATE INDEX IF NOT EXISTS ix_metrics_name_ts ON metrics(name, ts);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS ix_auth_failures ON auth_failures(client_id, ts);

CREATE TABLE IF NOT EXISTS ticket_settings (
    version INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, actor TEXT, reason TEXT, settings_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tickets (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id TEXT UNIQUE, customer_id TEXT NOT NULL, conversation_id TEXT,
    case_id TEXT, group_id TEXT, incident_key TEXT, status TEXT, category TEXT, family TEXT, severity TEXT,
    sentiment REAL DEFAULT 0, priority TEXT, priority_score REAL, intrinsic_score REAL, sla_tier TEXT,
    priority_override TEXT, priority_json TEXT, fields_json TEXT, missing_json TEXT DEFAULT '[]',
    created_at TEXT, updated_at TEXT, sla_anchor TEXT, pauses_json TEXT DEFAULT '[]',
    first_response_at TEXT, resolved_at TEXT, closed_at TEXT, assigned_agent TEXT, team TEXT, queue_reason TEXT,
    next_attempt_at TEXT, escalation_level INTEGER DEFAULT 0, sla_json TEXT DEFAULT '{}', pinned_json TEXT,
    contact_count INTEGER DEFAULT 1, info_requests INTEGER DEFAULT 0, last_info_request_at TEXT,
    merged_into TEXT, customer_tier TEXT, incident_id TEXT, sentiment_flags TEXT DEFAULT '[]', settings_version INTEGER);
CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status);
CREATE INDEX IF NOT EXISTS idx_tickets_customer ON tickets(customer_id, status);
CREATE INDEX IF NOT EXISTS idx_tickets_incident ON tickets(incident_key);
CREATE TABLE IF NOT EXISTS ticket_contacts (
    ticket_id TEXT PRIMARY KEY, name TEXT, email TEXT, phone TEXT, preferred_channel TEXT, extra_json TEXT);
CREATE TABLE IF NOT EXISTS ticket_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id TEXT, ts TEXT, kind TEXT, actor TEXT, detail_json TEXT);
CREATE INDEX IF NOT EXISTS idx_ticket_events ON ticket_events(ticket_id, id);
CREATE TABLE IF NOT EXISTS ticket_occurrences (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id TEXT, conversation_id TEXT, ts TEXT, kind TEXT,
    fingerprint TEXT UNIQUE, summary TEXT);
CREATE TABLE IF NOT EXISTS ticket_groups (
    group_id TEXT PRIMARY KEY, kind TEXT, key TEXT, created_at TEXT, title TEXT);
CREATE TABLE IF NOT EXISTS ticket_agents (
    agent_id TEXT PRIMARY KEY, name TEXT, team TEXT, skills_json TEXT, capacity INTEGER DEFAULT 5,
    level TEXT DEFAULT 'standard', status TEXT DEFAULT 'available', shift_open TEXT, shift_close TEXT,
    updated_at TEXT, last_assigned_at TEXT);
CREATE TABLE IF NOT EXISTS ticket_notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, ticket_id TEXT, audience TEXT, kind TEXT, message TEXT,
    meta_json TEXT);
CREATE TABLE IF NOT EXISTS rag_docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id TEXT NOT NULL, version TEXT NOT NULL, title TEXT, doc_type TEXT,
    policy_key TEXT, product TEXT, region TEXT, access_level TEXT, access_rank INTEGER, effective_date TEXT,
    expiry_date TEXT, status TEXT DEFAULT 'published', source TEXT, content_hash TEXT, ingested_at TEXT,
    ingested_by TEXT, warnings_json TEXT DEFAULT '[]', injection_removed INTEGER DEFAULT 0,
    aliases_json TEXT DEFAULT '[]', UNIQUE(doc_id, version));
CREATE INDEX IF NOT EXISTS ix_rag_docs_key ON rag_docs(policy_key);
CREATE TABLE IF NOT EXISTS rag_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, doc_row INTEGER NOT NULL, ord INTEGER, section TEXT, text TEXT,
    tokens_json TEXT);
CREATE INDEX IF NOT EXISTS ix_rag_chunks_doc ON rag_chunks(doc_row);
CREATE TABLE IF NOT EXISTS rag_rejects (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, source TEXT, actor TEXT, reasons_json TEXT);
CREATE TABLE IF NOT EXISTS sent_convs (
    conversation_id TEXT PRIMARY KEY, customer_id TEXT, started_at TEXT, last_at TEXT, status TEXT DEFAULT 'open',
    mood TEXT DEFAULT 'neutral', negative_since TEXT, urgent INTEGER DEFAULT 0, msg_count INTEGER DEFAULT 0, lang TEXT,
    risks_json TEXT DEFAULT '[]', timeout_checked INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS sent_msgs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL, seq INTEGER, at TEXT, text_masked TEXT,
    analysis_json TEXT);
CREATE INDEX IF NOT EXISTS ix_sent_msgs_conv ON sent_msgs(conversation_id, seq);
CREATE TABLE IF NOT EXISTS sent_escalations (
    id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL, customer_id TEXT, kind TEXT, queue TEXT,
    status TEXT, priority TEXT, created_at TEXT, scheduled_for TEXT, condition TEXT, reason TEXT,
    conditions_json TEXT DEFAULT '[]', summary TEXT, signals_json TEXT DEFAULT '{}', after_hours INTEGER DEFAULT 0,
    acknowledged_by TEXT, acknowledged_at TEXT, resolved_by TEXT, resolved_at TEXT, resolution_note TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS ix_sent_esc_status ON sent_escalations(status, queue);
CREATE INDEX IF NOT EXISTS ix_sent_esc_conv ON sent_escalations(conversation_id);
CREATE TABLE IF NOT EXISTS chat_sessions (
    id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, channel TEXT NOT NULL, status TEXT DEFAULT 'active',
    started_at TEXT, last_active TEXT, ended_at TEXT, end_reason TEXT, restored_from TEXT, language TEXT,
    preferred_language TEXT, state_json TEXT DEFAULT '{}', summary_json TEXT, purged INTEGER DEFAULT 0, turns INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_chat_sess_cust ON chat_sessions(customer_id, channel, status);
CREATE INDEX IF NOT EXISTS ix_chat_sess_status ON chat_sessions(status, last_active);
CREATE TABLE IF NOT EXISTS chat_turns (
    id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, seq INTEGER, at TEXT, role TEXT, text_masked TEXT,
    language TEXT, intents_json TEXT, entities_json TEXT);
CREATE INDEX IF NOT EXISTS ix_chat_turns_sess ON chat_turns(session_id, seq);
"""


class Store:
    """Thin thread-safe SQLite wrapper. Every multi-statement change goes through `tx()`."""

    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "kb.sqlite3"
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None,
                                     timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.executescript(SCHEMA)
        self._in_tx = False

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._in_tx:  # nested: join the outer transaction
                yield self._conn
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._in_tx = True
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            finally:
                self._in_tx = False

    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def query(self, sql: str, params: tuple | dict = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | dict = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    # ---- key/value ----
    def get_kv(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT value FROM kv WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    def set_kv(self, key: str, value: Any) -> None:
        self.execute("INSERT INTO kv(key, value) VALUES(?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    # ---- active version pointer ----
    def active_version(self) -> int | None:
        return self.get_kv("active_version")

    def set_active_version(self, vid: int | None) -> None:
        self.set_kv("active_version", vid)


class SnapshotStore:
    """Immutable per-version snapshots: manifest.json + chunks.json, written atomically."""

    def __init__(self, state_dir: Path):
        self.root = Path(state_dir) / "versions"
        self.root.mkdir(parents=True, exist_ok=True)

    def _dir(self, vid: int) -> Path:
        return self.root / f"v{vid:06d}"

    def exists(self, vid: int) -> bool:
        return (self._dir(vid) / "COMPLETE").exists()

    def write(self, vid: int, manifest: dict, chunks: list[dict], report: dict) -> None:
        final = self._dir(vid)
        tmp = self.root / f".tmp-v{vid:06d}-{os.getpid()}"
        if tmp.exists():
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        for name, data in (("manifest.json", manifest), ("chunks.json", chunks), ("report.json", report)):
            with open(tmp / name, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
                fh.flush()
                os.fsync(fh.fileno())
        (tmp / "COMPLETE").write_text("ok")
        if final.exists():
            shutil.rmtree(final)
        os.replace(tmp, final)

    def load(self, vid: int) -> tuple[dict, list[dict]]:
        d = self._dir(vid)
        if not (d / "COMPLETE").exists():
            raise FileNotFoundError(f"snapshot for version {vid} is missing or incomplete")
        manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        chunks = json.loads((d / "chunks.json").read_text(encoding="utf-8"))
        return manifest, chunks

    def delete(self, vid: int) -> None:
        shutil.rmtree(self._dir(vid), ignore_errors=True)

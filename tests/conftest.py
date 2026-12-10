import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from kbpipe.clock import FakeClock  # noqa: E402
from kbpipe.config import Config  # noqa: E402
from kbpipe.pipeline import Pipeline  # noqa: E402
from kbpipe.samples import write_samples  # noqa: E402

IST = ZoneInfo("Asia/Kolkata")


def at(h, m, day=1):
    return datetime(2026, 12, day, h, m, tzinfo=IST)


class Env:
    def __init__(self, tmp_path, **overrides):
        self.cfg = Config(base_dir=str(tmp_path), **overrides)
        self.cfg.validate()
        write_samples(self.cfg.source_path, self.cfg.eval_path)
        self.clock = FakeClock(at(1, 50))
        self.p = Pipeline(self.cfg, self.clock)
        self.admin = self.p.access.create_user("admin", "admin")
        self.src = self.cfg.source_path

    def run_until(self, dt, step=1):
        while self.clock.now() < dt:
            self.p.tick()
            self.clock.advance(minutes=step)
        self.p.tick()

    def deploy_baseline(self):
        """Day 1: schedule at 02:00, activate 02:30, stable by 02:35."""
        self.run_until(at(2, 40))
        assert self.p.store.active_version() == 1
        return 1

    def job(self, jid):
        return self.p.store.one("SELECT * FROM jobs WHERE id=?", (jid,))

    def version(self, vid):
        return self.p.store.one("SELECT * FROM versions WHERE id=?", (vid,))

    def add_doc(self, name, text):
        (self.src / name).write_text(text, encoding="utf-8")


NEW_DOC = ("# Returns FAQ\nDamaged items can be returned free of charge within 10 days using the "
           "prepaid label included in the box.\n")


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def make_env(tmp_path):
    def _make(**overrides):
        return Env(tmp_path, **overrides)
    return _make


# ------------------------------------------------------------------------------------------ media
import hashlib  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402

from kbpipe.media import samples as S  # noqa: E402
from kbpipe.media.ocr import TesseractEngine  # noqa: E402
from kbpipe.media.service import UploadedFile  # noqa: E402


class CachingEngine:
    """Real Tesseract, but each distinct (image, mode) is OCR'd once per test session."""
    _cache: dict = {}
    _real = None
    name = "caching-tesseract"

    def __init__(self):
        if CachingEngine._real is None:
            CachingEngine._real = TesseractEngine()
        self.calls = []

    def read(self, img, mode="main"):
        self.calls.append(mode)
        key = (hashlib.md5(img.convert("RGB").tobytes()).hexdigest(), img.size, mode)
        if key not in CachingEngine._cache:
            CachingEngine._cache[key] = CachingEngine._real.read(img, mode)
        return CachingEngine._cache[key]

    def read_qr(self, img):
        key = (hashlib.md5(img.convert("RGB").tobytes()).hexdigest(), img.size, "qr")
        if key not in CachingEngine._cache:
            CachingEngine._cache[key] = CachingEngine._real.read_qr(img)
        return CachingEngine._cache[key]


class SlowEngine(CachingEngine):
    """Delays the first `slow_calls` 'main' reads by `delay` seconds (simulates a slow OCR backend)."""

    def __init__(self, delay=1.0, slow_calls=1):
        super().__init__()
        self.delay, self.slow_calls, self.n = delay, slow_calls, 0

    def read(self, img, mode="main"):
        if mode == "main":
            self.n += 1
            if self.n <= self.slow_calls:
                time.sleep(self.delay)
        return super().read(img, mode)


class MediaEnv(Env):
    def __init__(self, tmp_path, engine=None, **overrides):
        overrides.setdefault("upload_retention_hours", 1.0)
        super().__init__(tmp_path, **overrides)
        self.clock.set(at(12, 0))                         # away from the 02:00 KB schedule
        self.engine = engine or CachingEngine()
        self.p._media_engine = self.engine
        self.agent = self.p.access.create_user("chat-frontend", "agent")
        self.notes: list[dict] = []
        self.p.media.notifiers.append(self.notes.append)

    def submit(self, message="", files=(), customer="cust1", case_id=None, client="web"):
        fs = [f if isinstance(f, UploadedFile) else UploadedFile(*(f if isinstance(f, tuple) else (f,)))
              for f in files]
        return self.p.media.submit(self.agent, customer, message, fs, case_id=case_id, client_id=client)

    def run_background(self):
        self.p.tick()
        self.p.media.drain(30)

    def uploads_on_disk(self):
        return [f for f in self.cfg.upload_path.rglob("*.bin")]

    def db_text(self) -> str:
        """Everything persisted in the database (excluding the raw uploads, which are the customer's files)."""
        self.p.store.execute("PRAGMA wal_checkpoint(FULL)")
        raw = self.p.store.db_path.read_bytes()
        wal = self.p.store.db_path.parent / "kb.sqlite3-wal"
        if wal.exists():
            raw += wal.read_bytes()
        return raw.decode("latin-1")


@pytest.fixture
def menv(tmp_path):
    return MediaEnv(tmp_path)


@pytest.fixture
def make_menv(tmp_path):
    def _make(**kw):
        return MediaEnv(tmp_path, **kw)
    return _make


INVOICE = S.to_png(S.invoice_image())


# ====================================================================================== tickets
class TicketEnv(Env):
    """Wed 2 Dec 2026 11:00 IST (a working day), two support agents and a lead on shift."""

    def __init__(self, tmp_path, settings=None, agents=True, **overrides):
        overrides.setdefault("tickets_enabled", True)
        overrides["ticket_settings"] = settings or {}
        super().__init__(tmp_path, **overrides)
        self.clock.set(at(11, 0, 2))
        self.t = self.p.tickets
        self.bot = self.p.access.create_user("chat-frontend", "agent")
        self.op = self.p.access.create_user("ops", "operator")
        self.aud = self.p.access.create_user("auditor", "auditor")
        self.notes: list[dict] = []
        self.t.notifiers.append(self.notes.append)
        if agents:
            allskills = ["billing", "delivery", "product", "account", "technical", "order", "general"]
            self.t.upsert_agent(self.admin, "asha", "Asha", "support", allskills, capacity=2)
            self.t.upsert_agent(self.admin, "ravi", "Ravi", "support", ["billing", "general"], capacity=2, level="senior")
            self.t.upsert_agent(self.admin, "lena", "Lena", "leads", allskills, capacity=5, level="senior")

    def submit(self, text, customer="cust1", conv_id=None, **kw):
        conv = text if isinstance(text, list) else [{"role": "customer", "text": text}]
        return self.t.create_from_conversation(self.bot, customer, conv, conversation_id=conv_id, client_id="web", **kw)

    def one(self, text, **kw):
        r = self.submit(text, **kw)
        assert len(r["tickets"]) == 1, r["tickets"]
        return r["tickets"][0]

    def view(self, tid):
        return self.t.get_ticket(self.op, tid)

    def events(self, tid, kind=None):
        ev = self.view(tid)["events"]
        return [e for e in ev if kind is None or e["kind"] == kind]

    def kinds(self, kind):
        return [n for n in self.notes if n["kind"] == kind]

    def go(self, day, h, m=0):
        self.clock.set(at(h, m, day))
        self.p.tick()

    def make_case(self, customer, files=(("invoice", False),), verified=None, observed=None, conflicts=()):
        import json as _j
        import secrets as _s
        cid = "c_" + _s.token_hex(4)
        sm = {"files": [{"label": f"file {i + 1}", "kind": k, "low_quality": lq, "reasons": []} for i, (k, lq) in enumerate(files)],
              "rejected": [], "comparison": {"items": [{"kind": c, "status": "conflict"} for c in conflicts],
                                             "confirmed": verified or {}, "evidence_only": observed or {}}}
        self.p.store.execute("INSERT INTO media_cases(case_id, customer_id, created_at, updated_at, status, rounds, claims_json, "
                             "summary_json, intent) VALUES(?,?,?,?,?,0,'{}',?,'other')",
                             (cid, customer, "x", "x", "verified", _j.dumps(sm)))
        return cid


@pytest.fixture
def tenv(tmp_path):
    return TicketEnv(tmp_path)


@pytest.fixture
def make_tenv(tmp_path):
    def _make(**kw):
        return TicketEnv(tmp_path, **kw)
    return _make


CHARGE = "I was charged twice Rs 2,499 for order ORD-48213907. Please email me at priya@example.com."
LATE = "Order ORD-99887766 has not been delivered for 9 days. My phone is +91 98450 12345."

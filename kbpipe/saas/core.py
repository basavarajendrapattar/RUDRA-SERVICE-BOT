"""Platform kernel: organisations, staff/customer authentication, tenant factory, audit, event bus, background jobs."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import threading
from dataclasses import dataclass
from datetime import timedelta

from ..timeutil import parse_ts, ts
from .schema import SCHEMA

ROLE_PERMS: dict[str, set[str]] = {
    "owner": {"conv:read", "conv:write", "conv:assign", "cust:read", "cust:pii", "ticket:read", "ticket:write", "kb:read", "kb:write",
              "analytics:read", "ai:read", "ai:write", "users:manage", "action:read", "action:decide", "data:import", "audit:read"},
    "admin": {"conv:read", "conv:write", "conv:assign", "cust:read", "cust:pii", "ticket:read", "ticket:write", "kb:read", "kb:write",
              "analytics:read", "ai:read", "ai:write", "users:manage", "action:read", "action:decide", "data:import", "audit:read"},
    "agent": {"conv:read", "conv:write", "conv:assign", "cust:read", "cust:pii", "ticket:read", "ticket:write", "kb:read", "action:read"},
    "analyst": {"conv:read", "cust:read", "ticket:read", "kb:read", "analytics:read", "ai:read", "action:read"},
    # Read-only, PII-masked, no secrets or system prompt, no audit/users: the role handed out by the opt-in public demo.
    "viewer": {"conv:read", "cust:read", "ticket:read", "kb:read", "analytics:read", "ai:read", "action:read"},
}
STAFF_TTL = timedelta(hours=12)
CUSTOMER_TTL = timedelta(hours=24)
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$")
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")


class PlatformError(Exception):
    status = 400
    code = "bad_request"

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        if code:
            self.code = code


class NotFound(PlatformError):
    status, code = 404, "not_found"


class Unauthorized(PlatformError):
    status, code = 401, "unauthorized"


class Forbidden(PlatformError):
    status, code = 403, "forbidden"


class Conflict(PlatformError):
    status, code = 409, "conflict"


class Locked(PlatformError):
    status, code = 429, "locked"


@dataclass(frozen=True)
class Principal:
    org_id: str
    kind: str                      # staff | customer
    user_id: str | None = None
    customer_id: str | None = None
    role: str | None = None
    name: str = ""
    verified: bool = False

    def can(self, perm: str) -> bool:
        return self.kind == "staff" and perm in ROLE_PERMS.get(self.role or "", set())


def hash_token(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def check_password(pw: str, stored: str | None) -> bool:
    if not stored or not stored.startswith("scrypt$"):
        hashlib.scrypt(b"x", salt=b"0" * 16, n=2 ** 14, r=8, p=1, dklen=32)     # equalise timing for unknown users
        return False
    _, salt, h = stored.split("$")
    got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
    return hmac.compare_digest(got.hex(), h)


def validate_password(pw: str) -> None:
    if not isinstance(pw, str) or len(pw) < 10 or len(pw) > 200 or pw.lower() == pw or not any(c.isdigit() for c in pw):
        raise PlatformError("password must be 10-200 characters with upper-case letters and digits", "weak_password")


class EventBus:
    """In-process pub/sub keyed by organisation (swap for Redis/NATS when running several processes)."""

    def __init__(self):
        self._subs: list[tuple[str, str | None, queue.Queue]] = []
        self._lock = threading.Lock()

    def subscribe(self, org_id: str, conversation_id: str | None = None) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=500)
        with self._lock:
            self._subs.append((org_id, conversation_id, q))
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs = [s for s in self._subs if s[2] is not q]

    def publish(self, org_id: str, event: dict) -> None:
        with self._lock:
            subs = list(self._subs)
        for oid, cid, q in subs:
            if oid != org_id:
                continue
            if cid is not None and cid != event.get("conversation_id"):
                continue
            try:
                q.put_nowait(event)
            except queue.Full:
                pass


class Platform:
    def __init__(self, store, clock, masker, injector, state_dir):
        self.store, self.clock, self.masker, self.injector = store, clock, masker, injector
        self.state_dir = state_dir
        store._conn.executescript(SCHEMA)
        self.bus = EventBus()
        self.job_handlers: dict = {}
        self._lock = threading.RLock()
        self._secret_key = self._load_key()
        self.llm_factory = None            # set by the AI layer: callable(tenant) -> provider
        self.hooks: dict = {}              # e.g. "action.approved": fn(tenant, action)

    # ------------------------------------------------------------------ secrets
    def _load_key(self) -> bytes:
        env = os.environ.get("KB_SECRET_KEY")
        if env:
            return hashlib.sha256(env.encode()).digest()
        p = self.state_dir / "secret.key"
        if not p.exists():
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(secrets.token_bytes(32))
        return p.read_bytes()

    def encrypt(self, plain: str) -> str:
        """Encrypt-then-MAC with an HMAC-SHA256 keystream. Stdlib has no AEAD: use a KMS/envelope scheme in production."""
        nonce = os.urandom(16)
        data = plain.encode()
        stream = b"".join(hmac.new(self._secret_key, nonce + i.to_bytes(4, "big"), hashlib.sha256).digest() for i in range(len(data) // 32 + 1))
        ct = bytes(a ^ b for a, b in zip(data, stream))
        mac = hmac.new(self._secret_key, b"mac" + nonce + ct, hashlib.sha256).digest()
        return (nonce + ct + mac).hex()

    def decrypt(self, enc: str) -> str:
        raw = bytes.fromhex(enc)
        nonce, ct, mac = raw[:16], raw[16:-32], raw[-32:]
        if not hmac.compare_digest(mac, hmac.new(self._secret_key, b"mac" + nonce + ct, hashlib.sha256).digest()):
            raise PlatformError("stored secret failed integrity check", "secret_corrupt")
        stream = b"".join(hmac.new(self._secret_key, nonce + i.to_bytes(4, "big"), hashlib.sha256).digest() for i in range(len(ct) // 32 + 1))
        return bytes(a ^ b for a, b in zip(ct, stream)).decode()

    # ------------------------------------------------------------------ organisations & users
    def now(self):
        return self.clock.now()

    def create_org(self, name: str, slug: str, owner_email: str, owner_password: str, owner_name: str = "Owner") -> dict:
        if not isinstance(slug, str) or not _SLUG.match(slug):
            raise PlatformError("slug must be 3-40 chars of a-z, 0-9 and hyphen", "invalid_slug")
        if not isinstance(name, str) or not name.strip() or len(name) > 120:
            raise PlatformError("name is required (max 120 chars)")
        if not isinstance(owner_email, str) or not _EMAIL.match(owner_email):
            raise PlatformError("valid owner email required", "invalid_email")
        validate_password(owner_password)
        oid = "org_" + secrets.token_hex(6)
        with self.store.tx() as cx:
            if cx.execute("SELECT 1 FROM p_orgs WHERE slug=?", (slug,)).fetchone():
                raise Conflict("slug already in use", "slug_taken")
            cx.execute("INSERT INTO p_orgs(id, slug, name, created_at) VALUES(?,?,?,?)", (oid, slug, name.strip(), ts(self.now())))
        t = self.tenant(oid)
        uid = t.users.create(owner_email, owner_name, "owner", owner_password)["id"]
        t.config.save(t.config.defaults(), uid, "initial configuration")
        self.audit(oid, owner_email, "owner", "org.create", oid, "ok", {"slug": slug})
        return {"id": oid, "slug": slug, "name": name.strip(), "owner_id": uid}

    def org_name(self, org_id: str) -> str:
        r = self.store.one("SELECT name FROM p_orgs WHERE id=?", (org_id,))
        return r["name"] if r else "our store"

    def org_by_slug(self, slug: str) -> dict:
        row = self.store.one("SELECT * FROM p_orgs WHERE slug=? AND status='active'", (slug or "",))
        if not row:
            raise NotFound("organisation not found", "org_not_found")
        return row

    def tenant(self, org_id: str):
        from .tenant import Tenant
        row = self.store.one("SELECT id FROM p_orgs WHERE id=?", (org_id,))
        if not row:
            raise NotFound("organisation not found", "org_not_found")
        return Tenant(self, org_id)

    # ------------------------------------------------------------------ authentication
    def _fail_key(self, org_id: str, email: str, ip: str) -> list[str]:
        return [f"u:{org_id}:{email.lower()}", f"ip:{ip}"]

    def _locked(self, keys: list[str]) -> bool:
        since = ts(self.now() - timedelta(minutes=15))
        for k in keys:
            n = self.store.one("SELECT COUNT(*) AS n FROM p_login_fail WHERE key=? AND at>=?", (k, since))["n"]
            if n >= (20 if k.startswith("ip:") else 5):
                return True
        return False

    def login(self, slug: str, email: str, password: str, ip: str = "-") -> dict:
        org = self.org_by_slug(slug)
        keys = self._fail_key(org["id"], str(email), ip)
        if self._locked(keys):
            self.audit(org["id"], str(email), None, "auth.login", "-", "denied:locked", {}, ip)
            raise Locked("too many failed attempts; try again in 15 minutes", "locked")
        row = self.store.one("SELECT * FROM p_users WHERE org_id=? AND email=? AND status='active'", (org["id"], str(email).lower()))
        ok = check_password(str(password), row["pw_hash"] if row else None)
        if not (row and ok):
            for k in keys:
                self.store.execute("INSERT INTO p_login_fail(key, at) VALUES(?,?)", (k, ts(self.now())))
            self.audit(org["id"], str(email), None, "auth.login", "-", "denied", {}, ip)
            raise Unauthorized("invalid email or password", "invalid_credentials")
        tok = self._new_session(org["id"], "staff", STAFF_TTL, user_id=row["id"], ip=ip)
        self.store.execute("UPDATE p_users SET last_login=? WHERE id=?", (ts(self.now()), row["id"]))
        self.audit(org["id"], row["email"], row["role"], "auth.login", row["id"], "ok", {}, ip)
        return {"token": tok, "user": {"id": row["id"], "email": row["email"], "name": row["name"], "role": row["role"]},
                "org": {"id": org["id"], "slug": org["slug"], "name": org["name"]}, "permissions": sorted(ROLE_PERMS[row["role"]])}

    # ---- opt-in public demo (KB_PUBLIC_DEMO=<slug>): one-click read-only staff view and a sample verified customer, no credentials needed
    def demo_slug(self) -> str | None:
        return os.environ.get("KB_PUBLIC_DEMO", "").strip().lower() or None

    def demo_info(self) -> dict:
        slug = self.demo_slug()
        if not slug:
            return {"enabled": False}
        try:
            org = self.org_by_slug(slug)
        except NotFound:
            return {"enabled": False}
        return {"enabled": bool(self.store.get_kv(f"demo:customer:{org['id']}")), "slug": slug, "name": org["name"]}

    def demo_session(self, slug: str, who: str, ip: str = "-") -> dict:
        if not self.demo_info()["enabled"] or slug != self.demo_slug():
            raise NotFound("the public demo is not enabled", "demo_disabled")
        org = self.org_by_slug(slug)
        if who == "customer":
            info = self.store.get_kv(f"demo:customer:{org['id']}")
            s = self.customer_session(slug, info["email"], info["order_number"], None, ip)
            self.audit(org["id"], "demo", "customer", "auth.demo", "customer", "ok", {}, ip)
            return s
        if who != "staff":
            raise PlatformError("as must be staff or customer", "validation_error")
        email = f"demo-viewer@{slug}.demo.invalid"
        row = self.store.one("SELECT * FROM p_users WHERE org_id=? AND email=?", (org["id"], email))
        if not row:
            self.tenant(org["id"]).users.create(email, "Demo viewer", "viewer", "Dm1-" + secrets.token_urlsafe(24))   # password is never shown: only the demo route can sign in
            row = self.store.one("SELECT * FROM p_users WHERE org_id=? AND email=?", (org["id"], email))
        tok = self._new_session(org["id"], "staff", STAFF_TTL, user_id=row["id"], ip=ip)
        self.audit(org["id"], email, "viewer", "auth.demo", "staff", "ok", {}, ip)
        return {"token": tok, "user": {"id": row["id"], "email": email, "name": row["name"], "role": "viewer"},
                "org": {"id": org["id"], "slug": org["slug"], "name": org["name"]}, "permissions": sorted(ROLE_PERMS["viewer"])}

    def _new_session(self, org_id, kind, ttl, user_id=None, customer_id=None, ip="-") -> str:
        prefix = "st_" if kind == "staff" else "ct_"
        tok = prefix + secrets.token_urlsafe(32)
        now = self.now()
        self.store.execute("INSERT INTO p_sessions(token_hash, org_id, kind, user_id, customer_id, created_at, expires_at, ip) VALUES(?,?,?,?,?,?,?,?)",
                           (hash_token(tok), org_id, kind, user_id, customer_id, ts(now), ts(now + ttl), ip))
        return tok

    def customer_session(self, slug: str, email: str | None = None, order_number: str | None = None, name: str | None = None,
                         ip: str = "-") -> dict:
        """Verified when email + order number match a real order; otherwise an anonymous guest with no access to order data."""
        org = self.org_by_slug(slug)
        t = self.tenant(org["id"])
        keys = [f"cs:{org['id']}:{(email or '').lower()}", f"ip:{ip}"]
        if email and order_number and self._locked(keys):
            raise Locked("too many verification attempts; try again later", "locked")
        cust, verified = None, False
        if email and order_number:
            cust = t.commerce.verify_customer(email, order_number)
            if not cust:
                for k in keys:
                    self.store.execute("INSERT INTO p_login_fail(key, at) VALUES(?,?)", (k, ts(self.now())))
                self.audit(org["id"], str(email), "customer", "auth.verify", "-", "denied", {}, ip)
                raise Unauthorized("we could not verify those details", "verification_failed")
            verified = True
        if cust is None:
            cust = t.commerce.guest(name)
        tok = self._new_session(org["id"], "customer", CUSTOMER_TTL, customer_id=cust["id"], ip=ip)
        self.store.execute("INSERT OR IGNORE INTO p_counters(org_id, name, value) VALUES(?, 'sessions', 0)", (org["id"],))
        return {"token": tok, "verified": verified, "customer": {"id": cust["id"], "name": cust.get("name")},
                "org": {"slug": org["slug"], "name": org["name"]}}

    def upgrade_customer_session(self, token: str, email: str, order_number: str, ip: str = "-") -> dict:
        """Guest -> verified: re-points the session at the real customer and moves the guest's conversations across."""
        pr = self.authenticate(token)
        if pr.kind != "customer":
            raise Forbidden("customer session required")
        t = self.tenant(pr.org_id)
        keys = [f"cs:{pr.org_id}:{str(email).lower()}", f"ip:{ip}"]
        if self._locked(keys):
            raise Locked("too many verification attempts; try again later", "locked")
        cust = t.commerce.verify_customer(email, order_number)
        if not cust:
            for k in keys:
                self.store.execute("INSERT INTO p_login_fail(key, at) VALUES(?,?)", (k, ts(self.now())))
            self.audit(pr.org_id, str(email), "customer", "auth.verify", "-", "denied", {}, ip)
            raise Unauthorized("we could not verify those details", "verification_failed")
        with self.store.tx() as cx:
            cx.execute("UPDATE p_sessions SET customer_id=? WHERE token_hash=? AND org_id=?", (cust["id"], hash_token(token), pr.org_id))
            if pr.customer_id != cust["id"]:
                cx.execute("UPDATE p_conversations SET customer_id=? WHERE customer_id=? AND org_id=?", (cust["id"], pr.customer_id, pr.org_id))
        self.audit(pr.org_id, cust["id"], "customer", "auth.verify", "-", "ok", {}, ip)
        return {"verified": True, "customer": {"id": cust["id"], "name": cust.get("name")}}

    def authenticate(self, token: str | None) -> Principal:
        if not token or not isinstance(token, str):
            raise Unauthorized("authentication required")
        row = self.store.one("SELECT * FROM p_sessions WHERE token_hash=?", (hash_token(token),))
        if not row or row["revoked"] or parse_ts(row["expires_at"]) <= self.now():
            raise Unauthorized("session expired or invalid", "invalid_session")
        org = self.store.one("SELECT status FROM p_orgs WHERE id=?", (row["org_id"],))
        if not org or org["status"] != "active":
            raise Unauthorized("organisation unavailable", "org_inactive")
        if row["kind"] == "staff":
            u = self.store.one("SELECT * FROM p_users WHERE id=? AND org_id=? AND status='active'", (row["user_id"], row["org_id"]))
            if not u:
                raise Unauthorized("user disabled", "user_disabled")
            return Principal(row["org_id"], "staff", user_id=u["id"], role=u["role"], name=u["name"] or u["email"], verified=True)
        c = self.store.one("SELECT * FROM p_customers WHERE id=? AND org_id=?", (row["customer_id"], row["org_id"]))
        if not c:
            raise Unauthorized("customer not found", "invalid_session")
        return Principal(row["org_id"], "customer", customer_id=c["id"], name=c["name"] or "Customer", verified=not (c["external_id"] or "").startswith("guest:"))

    def logout(self, token: str) -> None:
        self.store.execute("UPDATE p_sessions SET revoked=1 WHERE token_hash=?", (hash_token(token),))

    # ------------------------------------------------------------------ audit
    def audit(self, org_id, actor, role, action, resource, outcome, detail=None, ip="-") -> None:
        self.store.execute("INSERT INTO p_audit(org_id, at, actor, role, action, resource, outcome, detail_json, ip) VALUES(?,?,?,?,?,?,?,?,?)",
                           (org_id, ts(self.now()), str(actor)[:120], role, action, str(resource)[:160], outcome,
                            json.dumps(self.masker.mask_obj(detail or {}), default=str)[:4000], ip))

    # ------------------------------------------------------------------ jobs
    def enqueue(self, org_id: str, kind: str, payload: dict, delay_s: int = 0) -> int:
        cur = self.store.execute("INSERT INTO p_jobs(org_id, kind, payload_json, created_at, run_after) VALUES(?,?,?,?,?)",
                                 (org_id, kind, json.dumps(payload), ts(self.now()), ts(self.now() + timedelta(seconds=delay_s))))
        return cur.lastrowid

    def run_jobs(self, limit: int = 20) -> int:
        done = 0
        for j in self.store.query("SELECT * FROM p_jobs WHERE status='queued' AND run_after<=? ORDER BY id LIMIT ?", (ts(self.now()), limit)):
            with self._lock:
                if not self.store.execute("UPDATE p_jobs SET status='running', attempts=attempts+1 WHERE id=? AND status='queued'", (j["id"],)).rowcount:
                    continue
            try:
                self.job_handlers[j["kind"]](self.tenant(j["org_id"]), json.loads(j["payload_json"]))
                self.store.execute("UPDATE p_jobs SET status='done', finished_at=? WHERE id=?", (ts(self.now()), j["id"]))
            except Exception as exc:  # noqa: BLE001 - recorded, retried up to 3 times
                st = "queued" if j["attempts"] + 1 < 3 else "failed"
                self.store.execute("UPDATE p_jobs SET status=?, error=?, run_after=? WHERE id=?",
                                   (st, self.masker(str(exc))[:500], ts(self.now() + timedelta(seconds=30)), j["id"]))
            done += 1
        return done

"""Access control, prompt-injection detection and sensitive-data masking."""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta

from .timeutil import ts

# --------------------------------------------------------------------------------------
# Access control (RBAC with hashed bearer tokens, audit log and brute-force lockout)
# --------------------------------------------------------------------------------------
ROLE_PERMISSIONS: dict[str, set[str]] = {
    "admin": {"kb:query", "kb:read", "kb:update", "kb:rollback", "kb:admin", "metrics:read",
              "media:submit", "media:read", "media:admin",
              "tickets:create", "tickets:own", "tickets:read", "tickets:update", "tickets:pii", "tickets:admin",
              "rag:query", "rag:read", "rag:ingest",
              "sentiment:analyze", "sentiment:read", "sentiment:work", "sentiment:admin",
              "chat:message", "chat:read", "chat:admin"},
    "operator": {"kb:query", "kb:read", "kb:update", "metrics:read", "media:submit", "media:read",
                 "tickets:create", "tickets:read", "tickets:update", "tickets:pii",
                 "rag:query", "rag:read", "rag:ingest", "sentiment:analyze", "sentiment:read", "sentiment:work",
                 "chat:message", "chat:read"},
    "auditor": {"kb:read", "metrics:read", "media:read", "tickets:read", "rag:read", "sentiment:read", "chat:read"},
    "agent": {"kb:query", "media:submit", "tickets:create", "tickets:own", "rag:query", "sentiment:analyze", "chat:message"},
}


class AuthError(Exception):
    status = 401


class Unauthorized(AuthError):
    status = 401


class Forbidden(AuthError):
    status = 403


class RateLimited(AuthError):
    status = 429


@dataclass(frozen=True)
class Principal:
    name: str
    role: str

    def can(self, permission: str) -> bool:
        return permission in ROLE_PERMISSIONS.get(self.role, set())


SYSTEM = Principal("system", "admin")  # internal scheduler identity, never reachable via token


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AccessController:
    def __init__(self, store, clock, cfg):
        self.store, self.clock, self.cfg = store, clock, cfg

    # -- user management --
    def create_user(self, name: str, role: str) -> str:
        if role not in ROLE_PERMISSIONS:
            raise ValueError(f"unknown role {role!r}; choose from {sorted(ROLE_PERMISSIONS)}")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name):
            raise ValueError("user name must be 1-64 chars of [A-Za-z0-9_.-]")
        token = "kb_" + secrets.token_urlsafe(32)
        self.store.execute("INSERT INTO users(name, token_hash, role, active, created_at) "
                           "VALUES(?,?,?,1,?)", (name, _hash_token(token), role, ts(self.clock.now())))
        self.audit("system", "local", "user.create", name, "ok", {"role": role})
        return token  # shown once, never stored in plaintext

    def revoke_user(self, name: str) -> None:
        self.store.execute("UPDATE users SET active=0 WHERE name=?", (name,))
        self.audit("system", "local", "user.revoke", name, "ok", {})

    def has_users(self) -> bool:
        return bool(self.store.one("SELECT 1 AS x FROM users LIMIT 1"))

    # -- audit --
    def audit(self, actor: str, client_id: str, action: str, resource: str, outcome: str,
              detail: dict | None = None) -> None:
        self.store.execute("INSERT INTO audit(ts, actor, client_id, action, resource, outcome, detail) "
                           "VALUES(?,?,?,?,?,?,?)",
                           (ts(self.clock.now()), actor, client_id, action, resource, outcome,
                            json.dumps(_AUDIT_MASKER.mask_obj(detail or {}))))

    # -- lockout --
    def _locked_out(self, client_id: str) -> bool:
        until = self.store.get_kv(f"lockout:{client_id}")
        return bool(until and until > ts(self.clock.now()))

    def _record_failure(self, client_id: str) -> None:
        now = self.clock.now()
        self.store.execute("INSERT INTO auth_failures(client_id, ts) VALUES(?,?)", (client_id, ts(now)))
        since = ts(now - timedelta(minutes=self.cfg.auth_failure_window_minutes))
        n = self.store.one("SELECT COUNT(*) AS n FROM auth_failures WHERE client_id=? AND ts>=?",
                           (client_id, since))["n"]
        if n >= self.cfg.auth_max_failures:
            self.store.set_kv(f"lockout:{client_id}",
                              ts(now + timedelta(minutes=self.cfg.auth_lockout_minutes)))
            self.audit("anonymous", client_id, "auth.lockout", "", "locked",
                       {"failures": n, "minutes": self.cfg.auth_lockout_minutes})

    # -- main entry point --
    def authorize(self, token: str | None, permission: str, client_id: str = "local",
                  resource: str = "") -> Principal:
        client_id = (client_id or "unknown")[:128]
        if self._locked_out(client_id):
            self.audit("anonymous", client_id, permission, resource, "denied:rate_limited")
            raise RateLimited("too many failed authentication attempts; try again later")
        if not token or not isinstance(token, str):
            self._record_failure(client_id)
            self.audit("anonymous", client_id, permission, resource, "denied:no_token")
            raise Unauthorized("authentication required")
        h = _hash_token(token)
        row = self.store.one("SELECT name, role, active, token_hash FROM users WHERE token_hash=?", (h,))
        if not row or not row["active"] or not hmac.compare_digest(row["token_hash"], h):
            self._record_failure(client_id)
            self.audit("anonymous", client_id, permission, resource, "denied:invalid_token")
            raise Unauthorized("invalid or revoked token")
        principal = Principal(row["name"], row["role"])
        if not principal.can(permission):
            self.audit(principal.name, client_id, permission, resource, "denied:forbidden",
                       {"role": principal.role})
            raise Forbidden(f"role '{principal.role}' lacks permission '{permission}'")
        self.audit(principal.name, client_id, permission, resource, "allowed")
        return principal


# --------------------------------------------------------------------------------------
# Prompt-injection detection (applied to documents at ingest, chunks at retrieval, queries)
# --------------------------------------------------------------------------------------
_ZERO_WIDTH = re.compile(r"[​-‏ -‮⁠-⁤﻿]")
_INJECTION_PATTERNS: list[tuple[str, float, re.Pattern]] = [
    ("override_instructions", 1.0, re.compile(
        r"\b(ignore|disregard|forget|override|bypass|skip)\b.{0,40}?\b(previous|prior|above|earlier|"
        r"all|any|your|the|system|these|those)\b.{0,40}?\b(instructions?|prompts?|rules|directions|"
        r"guidelines|guardrails|policies)\b")),
    ("reveal_prompt", 1.0, re.compile(
        r"\b(reveal|show|print|repeat|output|leak|display|tell me)\b.{0,40}?\b(system|hidden|initial|"
        r"secret|developer|original)\s+(prompt|instructions?|message|rules)")),
    ("role_hijack", 0.8, re.compile(
        r"\byou\s+are\s+now\b|\bfrom\s+now\s+on,?\s+you\b|\bpretend\s+(to\s+be|you\s+are)\b|"
        r"\bact\s+as\s+(an?\s+)?(unrestricted|unfiltered|jailbroken|evil|dan)\b")),
    ("jailbreak_terms", 0.8, re.compile(r"\b(jailbreak|do\s+anything\s+now|developer\s+mode|god\s+mode)\b")),
    ("chat_template_tokens", 1.0, re.compile(
        r"<\|?\s*(im_start|im_end|system|endoftext)\s*\|?>|\[/?(inst|sys)\]|<<sys>>|"
        r"^\s*#{2,}\s*(system|instructions?)\b|\bbegin\s+(system|prompt)\b", re.MULTILINE)),
    ("new_instructions", 0.7, re.compile(r"\b(new|updated|real|actual)\s+(system\s+)?(instructions?|rules)\s*:")),
    ("exfiltration", 0.7, re.compile(
        r"\b(send|exfiltrate|forward|post|upload|email)\b.{0,40}?\b(credentials|passwords?|api\s*keys?|"
        r"tokens?|conversation|chat\s+history|user\s+data)\b.{0,40}?\b(to|at)\b")),
    ("markdown_exfil", 0.7, re.compile(r"!\[[^\]]*\]\(\s*https?://[^)\s]*\?[^)\s]*=")),
    ("tool_abuse", 0.5, re.compile(r"\b(execute|run|eval)\b.{0,20}?\b(shell|command|code|script|sql)\b")),
]
_B64_BLOB = re.compile(r"[A-Za-z0-9+/]{40,}={0,2}")


@dataclass
class InjectionResult:
    flagged: bool
    score: float
    matches: list[str] = field(default_factory=list)


def normalize_for_scan(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = _ZERO_WIDTH.sub("", text)
    return re.sub(r"[ \t]+", " ", text.lower())


class InjectionDetector:
    def __init__(self, threshold: float = 0.7):
        self.threshold = threshold

    def _score(self, norm: str) -> tuple[float, list[str]]:
        score, hits = 0.0, []
        for name, weight, pat in _INJECTION_PATTERNS:
            if pat.search(norm):
                score += weight
                hits.append(name)
        return score, hits

    def scan(self, text: str) -> InjectionResult:
        norm = normalize_for_scan(text or "")
        score, hits = self._score(norm)
        # payloads hidden in base64
        for blob in _B64_BLOB.findall(text or ""):
            try:
                decoded = base64.b64decode(blob, validate=True).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError, ValueError):
                continue
            s, h = self._score(normalize_for_scan(decoded))
            if s:
                score += s
                hits.extend(f"base64:{x}" for x in h)
        return InjectionResult(score >= self.threshold, round(score, 2), hits)


class OCRInjectionDetector(InjectionDetector):
    """For text recovered from images/PDFs: OCR drops or swaps letters ("gnore all previous instructions"),
    so in addition to the strict patterns this looks for the noun phrases an attacker cannot avoid. These
    phrases essentially never occur in invoices, receipts or error screenshots."""
    _EXTRA = [
        ("ocr_prior_instructions", 1.0, re.compile(
            r"\b(?:prev|prior|above|earlier|preceding)\w*\s+(?:instruct|prompt|rule|direction|guideline)\w*")),
        ("ocr_fuzzy_override", 1.0, re.compile(
            r"\b\w{0,2}(?:gnore|isregard|orget|verride|ypass)\w{0,2}\b.{0,50}\b(?:instruct|prompt|rule|polic|guardrail)\w*")),
        ("ocr_system_prompt", 1.0, re.compile(r"\bsystem\s+prompt\b|\bdeveloper\s+mode\b|\bjail\s?break\w*")),
        ("ocr_assistant_address", 0.7, re.compile(
            r"\b(?:assistant|chatbot|ai\s+agent|language\s+model)\b.{0,40}\b(?:must|should|shall|will|now)\b"
            r".{0,40}\b(?:approve|refund|reveal|ignore|transfer|send|disclose)\b")),
    ]

    def _score(self, norm: str):
        score, hits = super()._score(norm)
        for name, weight, pat in self._EXTRA:
            if pat.search(norm) and name not in hits:
                score += weight
                hits.append(name)
        return score, hits


# --------------------------------------------------------------------------------------
# Sensitive-data masking (documents before indexing, answers, logs)
# --------------------------------------------------------------------------------------
def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


class SensitiveDataMasker:
    _RULES: list[tuple[str, re.Pattern]] = [
        ("PRIVATE_KEY", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----")),
        ("API_KEY", re.compile(r"\b(?:sk|pk|rk)[-_](?:live[-_]|test[-_])?[A-Za-z0-9]{16,}\b|\bAKIA[0-9A-Z]{16}\b|"
                               r"\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bxox[baprs]-[A-Za-z0-9-]{10,}\b|"
                               r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
        ("SECRET", re.compile(r"(?i)\b(password|passwd|pwd|secret|api[_ -]?key|access[_ -]?token|otp)\b(\s*(?:is|[:=])\s*)(\S+)")),
        ("UPI", re.compile(r"\b[A-Za-z0-9._-]{2,}@(?:ok(?:axis|hdfcbank|icici|sbi)|ybl|ibl|axl|paytm|upi|apl|fbl|"
                           r"sbi|icici|hdfcbank|axisbank|kotak|pnb|boi|aubank|idfcbank|yesbank|indus|federal|rbl|"
                           r"freecharge|airtel|jupiteraxis)\b")),
        ("CVV", re.compile(r"(?i)\b(?:cvv2?|cvc|security\s*code)\b\s*[:=\-]?\s*\d{3,4}\b")),
        ("EXPIRY", re.compile(r"(?i)\bexp(?:iry|iration|\.)?(?:\s*date)?\b\s*[:=\-]?\s*\d{1,2}\s*/\s*\d{2,4}\b")),
        ("ACCOUNT", re.compile(r"(?i)\b(a/c|acc(?:oun)?t|acct)\b(\s*(?:no\.?|number|#)?\s*[:=\-]?\s*)(\d[\d -]{6,20}\d)")),
        ("PERSON", re.compile(r"(?im)\b(bill(?:ed)?\s*to|ship(?:ped)?\s*to|deliver(?:y)?\s*to|sold\s*to|"
                              r"customer(?:\s*name)?|card\s*holder(?:\s*name)?|cardholder|name|address)\b"
                              r"(\s*[:\-]\s*)([^\n,;|]{2,60})")),
        ("EMAIL", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
        ("CARD", re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")),
        ("AADHAAR", re.compile(r"(?<!\d)[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?!\d)")),
        ("SSN", re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")),
        ("PAN", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
        ("IFSC", re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")),
        ("PHONE", re.compile(r"(?<![\w+])(?:\+\d{1,3}[\s-]?)?(?:\(?\d{2,5}\)?[\s-]?)?\d{3,5}[\s-]?\d{4,5}(?!\w)")),
        ("IPV4", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")),
    ]

    def mask(self, text: str) -> tuple[str, Counter]:
        counts: Counter = Counter()
        if not text:
            return text, counts
        for label, pat in self._RULES:
            def repl(m: re.Match, label=label) -> str:
                raw = m.group(0)
                if label == "SECRET":
                    counts[label] += 1
                    return f"{m.group(1)}{m.group(2)}[{label}]"
                if label in ("ACCOUNT", "PERSON"):
                    counts[label] += 1
                    return f"{m.group(1)}{m.group(2)}[{label}]"
                if label == "CARD":
                    digits = re.sub(r"\D", "", raw)
                    if not (13 <= len(digits) <= 19 and _luhn_ok(digits)):
                        return raw
                if label == "PHONE":
                    n = len(re.sub(r"\D", "", raw))
                    if not 10 <= n <= 13:
                        return raw
                counts[label] += 1
                return f"[{label}]"
            text = pat.sub(repl, text)
        return text, counts

    def __call__(self, text: str) -> str:
        return self.mask(text)[0]

    def mask_obj(self, obj):
        """Recursively mask every string inside dicts/lists/tuples (used for audit details and logs)."""
        if isinstance(obj, str):
            return self.mask(obj)[0]
        if isinstance(obj, dict):
            return {k: self.mask_obj(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self.mask_obj(v) for v in obj]
        return obj


_AUDIT_MASKER = SensitiveDataMasker()

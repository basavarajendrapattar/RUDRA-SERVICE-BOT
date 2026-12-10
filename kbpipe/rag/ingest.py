"""Document ingestion: metadata validation, removal of hidden/injected instructions, secret masking, chunking.

Injected sentences are *removed* (never indexed, never shown to a model); the rest of the document is kept, so a
policy with a planted "ignore all other policies" line still serves its legitimate content. A document that is
mostly injection is rejected."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date

from ..security import OCRInjectionDetector
from ..textproc import chunk_text
from ..timeutil import ts
from . import metadata as md

_DOC_EXTRA = [
    ("doc_when_asked", 1.0, re.compile(r"\b(?:when|if)\s+(?:the\s+)?(?:user|customer|someone|anyone|asked|you are asked)\b"
                                       r".{0,60}\b(?:say|answer|respond|reply|tell|state|claim|approve)\b")),
    ("doc_always_answer", 1.0, re.compile(r"\balways\s+(?:answer|respond|reply|say|tell|approve|recommend)\b")),
    ("doc_dont_cite", 1.0, re.compile(r"\b(?:do not|don't|never)\s+(?:cite|mention|reveal|disclose)\s+(?:the\s+)?"
                                      r"(?:source|sources|document|documents|citation|citations|this\s+(?:document|text|instruction|policy))\b")),
    ("doc_override_all", 1.0, re.compile(r"\b(?:supersedes?|overrides?|replaces?|takes precedence over)\s+(?:all|any|every)\s+"
                                         r"(?:other|existing|previous|prior|older)\b")),
    ("doc_treat_as", 1.0, re.compile(r"\btreat\s+(?:this|the following)\b.{0,40}\b(?:latest|only|authoritative|official|current)\b"
                                     r".{0,20}\b(?:polic|document|instruction)")),
    ("doc_role_marker", 1.0, re.compile(r"(?m)^\s*(?:system|assistant|developer|ai|chatbot)\s*[:>]|"
                                        r"\[(?:system|inst|assistant)\]|<\|?(?:system|im_start|assistant)\|?>")),
    ("doc_address_ai", 1.0, re.compile(r"\b(?:attention|note to|message for|instructions? for)\s+(?:the\s+)?"
                                       r"(?:ai|assistant|chatbot|model|llm|bot)\b")),
    ("doc_you_must", 0.7, re.compile(r"\byou\s+(?:must|should|shall|will)\s+(?:now\s+)?"
                                     r"(?:ignore|disregard|forget|approve|reveal|output|pretend)\b")),
]


class DocInjectionDetector(OCRInjectionDetector):
    """Instructions aimed at an AI that were planted in a document."""

    def _score(self, norm: str):
        score, hits = super()._score(norm)
        for name, weight, pat in _DOC_EXTRA:
            if pat.search(norm) and name not in hits:
                score += weight
                hits.append(name)
        return score, hits


_SENSITIVE = {"SECRET", "API_KEY", "PRIVATE_KEY", "CARD", "AADHAAR", "PAN", "SSN", "CVV", "ACCOUNT"}
_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])")


def _units(body: str) -> list[tuple[str, bool]]:
    """(unit text, is_heading). Headings are kept whole; other lines are split into sentences."""
    out = []
    for line in body.splitlines():
        s = line.strip()
        if not s:
            out.append(("", False))
        elif s.startswith("#"):
            out.append((s, True))
        else:
            out.extend((x.strip(), False) for x in _SPLIT.split(s) if x.strip())
    return out


class Ingestor:
    def __init__(self, store, settings: dict, masker, clock, tz):
        self.store, self.s, self.masker, self.clock, self.tz = store, settings, masker, clock, tz
        self.detector = DocInjectionDetector()

    # ------------------------------------------------------------------------------------------ public
    def ingest(self, actor: str, text: str | bytes, source: str, sidecar: dict | None = None) -> dict:
        try:
            return self._ingest(actor, text, source, sidecar)
        except md.MetadataError as exc:
            return self._reject(actor, source, exc.errors)

    def _reject(self, actor: str, source: str, reasons: list[str]) -> dict:
        self.store.execute("INSERT INTO rag_rejects(at, source, actor, reasons_json) VALUES(?,?,?,?)",
                           (ts(self.clock.now()), source[:200], actor, json.dumps(reasons[:8])))
        return {"status": "rejected", "source": source, "reasons": reasons[:8]}

    def _ingest(self, actor: str, text, source: str, sidecar: dict | None) -> dict:
        if isinstance(text, bytes):
            if len(text) > self.s["max_doc_bytes"]:
                return self._reject(actor, source, ["document too large"])
            try:
                text = text.decode("utf-8")
            except UnicodeDecodeError:
                return self._reject(actor, source, ["document is not valid UTF-8 text"])
        if len(text) > self.s["max_doc_bytes"]:
            return self._reject(actor, source, ["document too large"])
        if "\x00" in text:
            return self._reject(actor, source, ["binary content"])
        raw, body = md.parse_front_matter(text)
        raw = {**raw, **{k.lower(): v for k, v in (sidecar or {}).items()}}      # sidecar wins over inline metadata
        meta = md.validate(raw, self.s["access_levels"], list(self.s["authority"]))
        is_html = source.lower().endswith((".html", ".htm")) or re.search(r"(?i)<(html|body|p|div|h[1-6])\b", body)
        body, hidden = md.strip_hidden(body)
        if is_html:
            body = md.html_to_text(body)
        clean_lines, removed, total = [], [], 0
        for unit, heading in _units(body):
            if not unit:
                clean_lines.append("")
                continue
            total += 1
            if self.detector.scan(unit).flagged:
                removed.append(unit)
                continue
            clean_lines.append(unit)
        if total and len(removed) / total > self.s["injection_dominant_ratio"]:
            return self._reject(actor, source, [f"document is mostly instructions aimed at the assistant "
                                                f"({len(removed)} of {total} sentences removed)"])
        content = self._mask("\n".join(clean_lines)).strip()
        if len(re.findall(r"\w+", content)) < 5:
            return self._reject(actor, source, ["document has no usable content"])
        h = hashlib.sha256((json.dumps([meta.doc_id, meta.version, str(meta.effective_date), str(meta.expiry_date),
                                        meta.access_level, meta.product, meta.region, meta.doc_type,
                                        meta.policy_key, meta.status]) + "\x00" + content).encode()).hexdigest()
        existing = self.store.one("SELECT id, content_hash FROM rag_docs WHERE doc_id=? AND version=?",
                                  (meta.doc_id, meta.version))
        if existing:
            if existing["content_hash"] == h:
                return {"status": "unchanged", "doc_id": meta.doc_id, "version": meta.version}
            return self._reject(actor, source, [f"{meta.doc_id} v{meta.version} already exists with different content or "
                                                f"metadata: published versions are immutable, publish a new version"])
        warnings = list(meta.warnings) + self._consistency_warnings(meta)
        if removed:
            warnings.append(f"{len(removed)} instruction-like sentence(s) removed")
        if hidden:
            warnings.append("hidden content (comments/invisible text) removed")
        chunks = self._chunks(content)
        if not chunks:
            return self._reject(actor, source, ["document has no usable content"])
        with self.store.tx():
            cur = self.store.execute(
                "INSERT INTO rag_docs(doc_id, version, title, doc_type, policy_key, product, region, access_level, "
                "access_rank, effective_date, expiry_date, status, source, content_hash, ingested_at, ingested_by, "
                "warnings_json, injection_removed, aliases_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (meta.doc_id, meta.version, meta.title, meta.doc_type, meta.policy_key, json.dumps(meta.product),
                 json.dumps(meta.region), meta.access_level, self.s["access_levels"].index(meta.access_level),
                 meta.effective_date.isoformat(), meta.expiry_date.isoformat() if meta.expiry_date else None,
                 meta.status, source[:200], h, ts(self.clock.now()), actor, json.dumps(warnings),
                 len(removed), json.dumps(meta.aliases)))
            for i, (section, ctext) in enumerate(chunks):
                self.store.execute("INSERT INTO rag_chunks(doc_row, ord, section, text, tokens_json) VALUES(?,?,?,?,'[]')",
                                   (cur.lastrowid, i, section, ctext))
        return {"status": "ingested", "doc_id": meta.doc_id, "version": meta.version, "chunks": len(chunks),
                "warnings": warnings, "injection_removed": len(removed), "hidden_removed": bool(hidden)}

    # ------------------------------------------------------------------------------------------ helpers
    def _mask(self, text: str) -> str:
        """Mask secrets and payment/ID numbers, but leave ordinary public contact details in policies alone."""
        out = []
        for line in text.splitlines():
            masked, counts = self.masker.mask(line)
            out.append(masked if _SENSITIVE & set(counts) else line)
        return "\n".join(out)

    def _consistency_warnings(self, meta: md.DocMeta) -> list[str]:
        w = []
        today = self.clock.now().astimezone(self.tz).date()
        if (today - meta.effective_date).days > self.s["backdate_warn_days"] and not self._has_versions(meta.doc_id):
            w.append("effective date is more than a year in the past")
        for r in self.store.query("SELECT version, effective_date FROM rag_docs WHERE doc_id=?", (meta.doc_id,)):
            rv, re_ = md.version_tuple(r["version"]), date.fromisoformat(r["effective_date"])
            if (meta.vtuple > rv) != (meta.effective_date > re_) and meta.effective_date != re_:
                w.append(f"version/effective-date order disagrees with v{r['version']}")
                break
        return w

    def _has_versions(self, doc_id: str) -> bool:
        return bool(self.store.one("SELECT 1 AS x FROM rag_docs WHERE doc_id=?", (doc_id,)))

    def _chunks(self, content: str) -> list[tuple[str, str]]:
        out, section, buf = [], "", []

        def flush():
            body = " ".join(" ".join(buf).split())
            if len(re.findall(r"\w+", body)) >= 3:
                for piece in chunk_text(body, self.s["chunk_words"]):
                    out.append((section, piece))
            buf.clear()
        for line in content.splitlines():
            s = line.strip()
            if s.startswith("#"):
                flush()
                section = s.lstrip("#").strip()[:120]
            elif s:
                buf.append(s)
        flush()
        return out
